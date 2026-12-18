"""Custom artifact ENGINE: match a definition against a file and turn it into records / artifacts.

``parse_file(defn, path, info)`` is the single entry point used by the live test, the re-run job, the ingest hook and
the sandbox. ``path`` is a file the engine may read; SQLite input is ALWAYS copied to a private temporary file first
(the item, the evidence and the case store are never opened as a database). The result is plain JSON-able data::

    {"matched": bool, "reasons": [...], "errors": [...],
     "outputs": [{"name", "artifact_type", "category", "fields": [{"name", "type"}], "total", "truncated",
                  "errors": [{"record", "message"}], "records": [record, ...]}]}
    record = {"n", "locator", "values": {field: value}, "raw": {field: raw}, "ts", "ts_basis", "title",
              "errors": [...], "entities": [[type, value, display]], "comm": {...} | None}

``to_artifacts(defn, result)`` converts it into the analyse() artifact / comms / entity structures, every artifact
carrying the definition's id, version and SHA-256 (data._custom and the locator ``custom:<id>@v<version>:...``).
"""
from __future__ import annotations

import csv
import fnmatch
import io
import json
import os
import re
import shutil
import tempfile
from typing import Any, Optional

from . import paths, timeconv
from .defs import DEVICE_OWNER, _flags
from .sqlsafe import SqlError, open_readonly, run_select

HEAD = 64 * 1024
SQLITE_MAGIC = b"SQLite format 3\x00"
MAX_TEXT_READ = 256 * 1024 * 1024
MAX_LINE = 64 * 1024
PREVIEW_ROWS = 200


class DefinitionError(Exception):
    pass


# ------------------------------------------------------------------ info / matching
def file_info(path: str, name: str | None = None, vpath: str = "", mime: str = "", category: str = "",
              size: int | None = None) -> dict:
    with open(path, "rb") as f:
        head = f.read(HEAD)
    return {"name": name or os.path.basename(path), "vpath": vpath or "", "mime": mime or "",
            "category": category or "", "size": os.path.getsize(path) if size is None else size, "head": head}


def _glob_any(value: str, globs: list[str]) -> bool:
    v = (value or "").lower()
    return any(fnmatch.fnmatchcase(v, g.lower()) for g in globs)


def prefilter(defn: dict, info: dict) -> tuple[bool, list[str]]:
    """Cheap checks on name / path / mime / size (no content). Used to pick candidate items from the case."""
    m = defn.get("match") or {}
    why = []
    if m.get("name"):
        if not _glob_any(info.get("name", ""), m["name"]):
            return False, [f"name does not match {', '.join(m['name'])}"]
        why.append("name matches")
    if m.get("path"):
        if not _glob_any(info.get("vpath", ""), m["path"]):
            return False, [f"path does not match {', '.join(m['path'])}"]
        why.append("path matches")
    if m.get("mime"):
        if not _glob_any(info.get("mime", ""), m["mime"]):
            return False, [f"MIME type {info.get('mime') or '?'} does not match {', '.join(m['mime'])}"]
        why.append("MIME type matches")
    lim = int(m.get("max_size_mb") or 256) * 1024 * 1024
    if (info.get("size") or 0) > lim:
        return False, [f"larger than {m.get('max_size_mb')} MB limit of the definition"]
    return True, why


def _content_check(defn: dict, info: dict) -> tuple[bool, list[str]]:
    m = defn.get("match") or {}
    if not m.get("content"):
        return True, []
    from ..textutil import decode_bytes
    text = decode_bytes(info.get("head") or b"")[0]
    if re.search(m["content"], text, re.I | re.M):
        return True, ["content regex found in the first 64 KiB"]
    return False, ["content regex not found in the first 64 KiB"]


# ------------------------------------------------------------------ field conversion
def _jsonable(v):
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        return {"hex": b[:256].hex(), "length": len(b)}
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    try:
        return json.loads(json.dumps(v, default=str))
    except Exception:  # noqa: BLE001
        return str(v)


def convert_field(f: dict, raw) -> tuple[Any, Optional[str], Optional[float], str]:
    """(value, error, epoch, basis) for one mapped field."""
    t = f.get("type") or "text"
    if raw is None or (isinstance(raw, str) and raw == "" and t != "text"):
        return None, None, None, ""
    try:
        if t == "text":
            if isinstance(raw, (bytes, bytearray, memoryview)):
                b = bytes(raw)
                try:
                    return b.decode("utf-8"), None, None, ""
                except UnicodeDecodeError:
                    return b.decode("latin-1"), "binary value decoded as Latin-1", None, ""
            if isinstance(raw, (dict, list)):
                return json.dumps(raw, ensure_ascii=False), None, None, ""
            return str(raw), None, None, ""
        if t == "int":
            if isinstance(raw, bool):
                return int(raw), None, None, ""
            s = str(raw).strip().replace(",", "")
            return int(float(s)) if re.fullmatch(r"[+-]?\d+\.0*", s) else int(s), None, None, ""
        if t == "float":
            return float(str(raw).strip().replace(",", "")), None, None, ""
        if t == "bool":
            s = str(raw).strip().lower()
            if s in ("1", "true", "yes", "y", "t", "on"):
                return True, None, None, ""
            if s in ("0", "false", "no", "n", "f", "off", ""):
                return False, None, None, ""
            return None, f"{f['name']}: not a boolean ({str(raw)[:40]!r})", None, ""
        if t == "hex":
            b = bytes(raw) if isinstance(raw, (bytes, bytearray, memoryview)) else str(raw).encode("utf-8")
            return b[:4096].hex(), None, None, ""
        if t == "timestamp":
            ts, basis = timeconv.convert(raw, f.get("preset") or "auto", f.get("tz"), f.get("format"))
            if ts is None:
                return None, f"{f['name']}: {basis or 'not a time'} (raw {str(raw)[:40]!r})", None, basis
            from ..textutil import iso
            return iso(ts), None, ts, basis
    except (ValueError, TypeError, OverflowError) as e:
        return None, f"{f['name']}: cannot convert {str(raw)[:40]!r} to {t} ({e})", None, ""
    return _jsonable(raw), None, None, ""


def _title(tpl: str, values: dict) -> str:
    if not tpl:
        return ""

    def sub(m):
        v = values.get(m.group(1))
        if isinstance(v, float):
            return f"{v:,.2f}".rstrip("0").rstrip(".") if v != int(v) else f"{int(v):,}"
        return "" if v is None else str(v)
    return re.sub(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", sub, tpl).strip()[:300]


def _entities(f: dict, value) -> list[list]:
    if value in (None, "") or not f.get("entity"):
        return []
    from ..entities import extract_entities
    s = str(value)
    ent = f["entity"]
    if ent == "auto":
        return [[e["type"], e["value"], e.get("display") or e["value"]] for e in extract_entities(s, limit=50)]
    found = [[e["type"], e["value"], e.get("display") or e["value"]] for e in extract_entities(s, limit=50, want={ent})]
    if found:
        return found
    v = s.strip()
    if ent == "phone":
        from ..entities import norm_phone
        v = norm_phone(v) or v
    elif ent in ("email", "upi", "domain"):
        v = v.lower()
    return [[ent, v[:500], s.strip()[:500]]] if v else []


def _party(s) -> str:
    from ..parsers.chats import normalise_party
    return normalise_party(str(s or ""))


def build_record(out: dict, n: int, locator: str, getter, auto_keys: list | None = None) -> dict:
    """Map one raw record (getter(source) -> raw value) through the output's field definitions."""
    fields = out.get("fields") or []
    if not fields:
        fields = [{"name": re.sub(r"\W", "_", str(k))[:64] or f"f{i}", "source": k, "type": "auto"}
                  for i, k in enumerate(auto_keys or [])]
    values, raw, errors, ents = {}, {}, [], []
    ts_basis = {}
    epochs = {}
    for f in fields:
        try:
            r = getter(f["source"])
        except Exception as e:  # noqa: BLE001
            r = None
            errors.append(f"{f['name']}: {type(e).__name__}: {e}")
        if f.get("type") == "auto":
            values[f["name"]] = _jsonable(r)
            continue
        v, err, ep, basis = convert_field(f, r)
        values[f["name"]] = v
        if f.get("type") == "timestamp" and r is not None:
            raw[f["name"]] = _jsonable(r)
            if basis:
                ts_basis[f["name"]] = basis
            if ep is not None:
                epochs[f["name"]] = ep
        if err:
            errors.append(err)
        ents.extend(_entities(f, v))
    ts = epochs.get(out.get("ts_field")) if out.get("ts_field") else None
    rec = {"n": n, "locator": locator, "values": values, "raw": raw, "ts": ts,
           "ts_basis": ts_basis.get(out.get("ts_field")) if out.get("ts_field") else None,
           "all_ts_basis": ts_basis, "title": _title(out.get("title") or "", values), "errors": errors,
           "entities": ents, "comm": None}
    c = out.get("comms")
    if c:
        rec["comm"] = _comm(c, values)
    return rec


def _comm(c: dict, values: dict) -> Optional[dict]:
    owner = c.get("owner") or DEVICE_OWNER
    if c.get("party"):
        other = _party(values.get(c["party"]))
        if not other:
            return None
        direction = "in"
        if c.get("direction_field"):
            dv = values.get(c["direction_field"])
            if dv is not None and str(dv).strip().lower() in {x.lower() for x in c.get("outgoing") or []}:
                direction = "out"
        s, r = (owner, other) if direction == "out" else (other, owner)
        chat = other
    else:
        s, r = _party(values.get(c.get("sender"))), _party(values.get(c.get("recipient")))
        if not s or not r:
            return None
        direction = "out" if s == owner else "in"
        chat = r if direction == "out" else s
    if c.get("chat") and values.get(c["chat"]) not in (None, ""):
        chat = str(values[c["chat"]])
    text = values.get(c["text"]) if c.get("text") else None
    return {"channel": c.get("channel") or "chat", "sender": s, "recipient": r, "direction": direction,
            "chat": chat, "text": None if text is None else str(text)}


# ------------------------------------------------------------------ readers
def _read_text(path: str, encoding: str = "auto", limit: int = MAX_TEXT_READ) -> tuple[str, str, bool]:
    with open(path, "rb") as f:
        data = f.read(limit + 1)
    trunc = len(data) > limit
    data = data[:limit]
    from ..textutil import decode_bytes
    if encoding and encoding != "auto":
        try:
            return data.decode(encoding, "replace").lstrip("\ufeff"), encoding, trunc
        except LookupError:
            raise DefinitionError(f"Unknown text encoding {encoding!r}")
    t, enc = decode_bytes(data)
    return t.lstrip("\ufeff"), enc, trunc


class _Out:
    def __init__(self, out: dict, preview: int | None):
        self.o = out
        self.preview = preview
        self.records: list = []
        self.total = 0
        self.errors: list = []
        self.err_count = 0
        self.truncated = False
        self.fields = [{"name": f["name"], "type": f.get("type", "text")} for f in out.get("fields") or []]

    @property
    def full(self) -> bool:
        return self.total >= int(self.o.get("max_records") or 200_000)

    def add(self, rec: dict):
        self.total += 1
        if rec["errors"]:
            self.err_count += 1
            if len(self.errors) < 200:
                self.errors.extend({"record": rec["n"], "message": e} for e in rec["errors"][:5])
        if not self.fields and rec["values"]:
            self.fields = [{"name": k, "type": "auto"} for k in rec["values"]]
        if self.preview is None or len(self.records) < self.preview:
            self.records.append(rec)
        if self.full:
            self.truncated = True

    def fail(self, msg: str):
        self.err_count += 1
        self.errors.append({"record": None, "message": msg})

    def result(self) -> dict:
        return {"name": self.o["name"], "artifact_type": self.o["artifact_type"], "category": self.o["category"],
                "fields": self.fields, "total": self.total, "truncated": self.truncated,
                "error_count": self.err_count, "errors": self.errors, "records": self.records,
                "conversation": bool((self.o.get("comms") or {}).get("conversation"))}


def _sqlite(defn, path, info, preview, res):
    if not (info.get("head") or b"").startswith(SQLITE_MAGIC):
        res["matched"] = False
        res["reasons"].append("not a SQLite database")
        return
    fd, tmp = tempfile.mkstemp(prefix="ca_custom_", suffix=".sqlite")
    os.close(fd)
    con = None
    try:
        shutil.copyfile(path, tmp)            # always a private copy: the source is never opened as a database
        con = open_readonly(tmp)
        tables = {r[0].lower(): r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        m = defn.get("match") or {}
        missing = [t for t in m.get("tables") or [] if t.lower() not in tables]
        if missing:
            res["matched"] = False
            res["reasons"].append(f"missing table(s): {', '.join(missing)}")
            return
        for t, cols in (m.get("columns") or {}).items():
            if t.lower() not in tables:
                res["matched"] = False
                res["reasons"].append(f"missing table {t}")
                return
            have = {r[1].lower() for r in con.execute(f'PRAGMA table_info("{tables[t.lower()]}")')}
            miss = [c for c in cols if c.lower() not in have]
            if miss:
                res["matched"] = False
                res["reasons"].append(f"table {t} lacks column(s): {', '.join(miss)}")
                return
        if m.get("tables") or m.get("columns"):
            res["reasons"].append("required tables/columns present")
        for out in defn["outputs"]:
            o = _Out(out, preview)
            try:
                for n, (cols, row) in enumerate(run_select(con, out["sql"], out.get("timeout", 30),
                                                           out.get("max_records", 200_000)), 1):
                    lc = {c.lower(): i for i, c in enumerate(cols)}
                    rid = row[lc["_rowid"]] if "_rowid" in lc else (row[lc["rowid"]] if "rowid" in lc else None)
                    loc = f"row={n}" + (f";rowid={rid}" if rid is not None else "")

                    def g(src, row=row, lc=lc):
                        s = str(src)
                        if s.startswith("#") and s[1:].isdigit():
                            i = int(s[1:]) - 1
                            return row[i] if 0 <= i < len(row) else None
                        i = lc.get(s.lower())
                        return row[i] if i is not None else None
                    o.add(build_record(out, n, loc, g, [c for c in cols]))
                    if o.full:
                        break
            except SqlError as e:
                o.fail(f"{out['name']}: {e}")
            res["outputs"].append(o.result())
    except Exception as e:  # noqa: BLE001
        import sqlite3
        if isinstance(e, sqlite3.DatabaseError):
            res["errors"].append(f"SQLite: {e}")
        else:
            raise
    finally:
        if con is not None:
            con.close()
        try:
            os.remove(tmp)
        except OSError:
            pass


def _regex(defn, path, info, preview, res):
    for out in defn["outputs"]:
        o = _Out(out, preview)
        text, enc, trunc = _read_text(path, out.get("encoding") or "auto")
        if trunc:
            res["errors"].append(f"text longer than {MAX_TEXT_READ >> 20} MiB: only the start was parsed")
        rx = re.compile(out["pattern"], _flags(out.get("flags")))
        groups = list(rx.groupindex)
        n = 0
        if out.get("mode") == "multiline":
            line, last = 1, 0
            for m in rx.finditer(text):
                line += text.count("\n", last, m.start())
                last = m.start()
                n += 1
                o.add(build_record(out, n, f"line={line};offset={m.start()}",
                                   lambda s, m=m: m.groupdict().get(s), groups))
                if o.full:
                    break
        else:
            for ln, l in enumerate(text.splitlines(), 1):
                m = rx.search(l[:MAX_LINE])
                if not m:
                    continue
                n += 1
                o.add(build_record(out, n, f"line={ln}", lambda s, m=m: m.groupdict().get(s), groups))
                if o.full:
                    break
        res["outputs"].append(o.result())


def _json(defn, path, info, preview, res):
    m = defn.get("match") or {}
    docs_cache: dict = {}
    for out in defn["outputs"]:
        o = _Out(out, preview)
        key = bool(out.get("jsonl"))
        if key not in docs_cache:
            text, _enc, trunc = _read_text(path)
            if out.get("jsonl"):
                docs = []
                for ln, l in enumerate(text.splitlines(), 1):
                    if l.strip():
                        try:
                            docs.append((ln, json.loads(l)))
                        except ValueError as e:
                            o.fail(f"line {ln}: invalid JSON ({e})")
            else:
                try:
                    docs = [(None, json.loads(text))]
                except ValueError as e:
                    res["matched"] = False
                    res["reasons"].append(f"not valid JSON ({e})" + (" - file truncated by size limit" if trunc else ""))
                    return
            docs_cache[key] = docs
        docs = docs_cache[key]
        for k in m.get("keys") or []:
            if not any(True for _d in docs for _ in paths.select(_d[1], k, limit=1)):
                res["matched"] = False
                res["reasons"].append(f"required key {k!r} not present")
                return
        n = 0
        for ln, doc in docs:
            for rec, parents in paths.select(doc, out.get("records") or "$"):
                n += 1
                loc = (f"line={ln}" if ln else f"record={n}") + f";path={out.get('records') or '$'}"
                keys = list(rec.keys()) if isinstance(rec, dict) else ["value"]

                def g(src, rec=rec, parents=parents):
                    if not isinstance(rec, dict) and src == "value":
                        return rec
                    return paths.get(rec, src, parents)
                o.add(build_record(out, n, loc, g, keys))
                if o.full:
                    break
            if o.full:
                break
        res["outputs"].append(o.result())
    if m.get("keys"):
        res["reasons"].append("required keys present")


def _csv(defn, path, info, preview, res):
    m = defn.get("match") or {}
    for out in defn["outputs"]:
        o = _Out(out, preview)
        text, _enc, _t = _read_text(path, out.get("encoding") or "auto")
        lines = text.splitlines()
        skip = int(out.get("skip_rows") or 0)
        body = "\n".join(lines[skip:])
        first = lines[skip] if len(lines) > skip else ""
        dl = out.get("delimiter") or max(",;\t|", key=first.count)
        reader = csv.reader(io.StringIO(body), delimiter=dl)
        header = None
        if out.get("header", True):
            header = next(reader, None) or []
            header = [h.strip().strip("\ufeff") for h in header]
        need = m.get("headers") or []
        if need:
            have = {h.lower() for h in header or []}
            miss = [h for h in need if h.lower() not in have]
            if miss:
                res["matched"] = False
                res["reasons"].append(f"missing CSV column(s): {', '.join(miss)}")
                return
        hidx = {h.lower(): i for i, h in enumerate(header or [])}
        keys = header or []
        n = 0
        for row in reader:
            if not any(x.strip() for x in row):
                continue
            n += 1
            if not keys:
                keys = [f"col{i + 1}" for i in range(len(row))]

            def g(src, row=row):
                s = str(src)
                if s.startswith("#") and s[1:].isdigit():
                    i = int(s[1:]) - 1
                elif s.lower() in hidx:
                    i = hidx[s.lower()]
                elif re.fullmatch(r"col\d+", s):
                    i = int(s[3:]) - 1
                else:
                    return None
                return row[i] if 0 <= i < len(row) else None
            o.add(build_record(out, n, f"row={n + skip + (1 if header is not None else 0)}", g, keys))
            if o.full:
                break
        res["outputs"].append(o.result())
    if m.get("headers"):
        res["reasons"].append("required CSV columns present")


def _xml(defn, path, info, preview, res):
    import xml.etree.ElementTree as ET
    m = defn.get("match") or {}
    text, _enc, trunc = _read_text(path)
    if "<!ENTITY" in text[:65536].upper():
        res["matched"] = False
        res["reasons"].append("XML with entity declarations is not parsed (entity expansion risk)")
        return
    try:
        root = ET.fromstring(text.encode("utf-8"))
    except ET.ParseError as e:
        res["matched"] = False
        res["reasons"].append(f"not well-formed XML ({e})" + (" - file truncated by size limit" if trunc else ""))
        return
    for el in root.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.rsplit("}", 1)[1]
    if m.get("root"):
        if root.tag.lower() != m["root"].lower():
            res["matched"] = False
            res["reasons"].append(f"root element is <{root.tag}>, not <{m['root']}>")
            return
        res["reasons"].append(f"root element <{root.tag}>")
    for out in defn["outputs"]:
        o = _Out(out, preview)
        xp = out.get("xpath") or ".//*"
        els = [root] if xp in (".", "./") else root.findall(xp)
        for n, el in enumerate(els, 1):
            keys = [f"@{k}" for k in el.attrib] + ([c.tag for c in el][:50])
            o.add(build_record(out, n, f"element={n};xpath={xp}", lambda s, el=el: paths.xml_get(el, s), keys))
            if o.full:
                break
        res["outputs"].append(o.result())


def _python(defn, path, info, preview, res):
    ns: dict = {"__name__": f"ca_plugin_{defn.get('id')}", "__file__": f"<plugin {defn.get('id')}>"}
    exec(compile(defn["code"], ns["__file__"], "exec"), ns)  # noqa: S102 - examiner plugin, explicitly enabled
    pinfo = {k: info.get(k) for k in ("name", "vpath", "size", "mime", "category")}
    pinfo["head"] = (info.get("head") or b"")[:4096]
    if callable(ns.get("match")):
        if not ns["match"](dict(pinfo)):
            res["matched"] = False
            res["reasons"].append("plugin match() returned False")
            return
        res["reasons"].append("plugin match() returned True")
    if not callable(ns.get("parse")):
        raise DefinitionError("plugin defines no parse(stream, info)")
    out = defn["outputs"][0]
    o = _Out(out, preview)
    with open(path, "rb") as f:
        for n, rec in enumerate(ns["parse"](f, dict(pinfo)), 1):
            if not isinstance(rec, dict):
                o.fail(f"record {n}: plugin yielded {type(rec).__name__}, not dict")
                continue
            keys = [k for k in rec if not str(k).startswith("_")]
            r = build_record(out, n, str(rec.get("_locator") or f"record={n}"), lambda s, rec=rec: rec.get(s), keys)
            if r["ts"] is None and rec.get("_ts") is not None:
                ts, basis = timeconv.convert(rec["_ts"], "unix_s")
                r["ts"], r["ts_basis"] = ts, "plugin _ts (epoch seconds)" if ts is not None else basis
            if rec.get("_title") and not r["title"]:
                r["title"] = str(rec["_title"])[:300]
            o.add(r)
            if o.full:
                break
    res["outputs"].append(o.result())


READERS = {"sqlite": _sqlite, "regex": _regex, "json": _json, "csv": _csv, "xml": _xml, "python": _python}


def parse_file(defn: dict, path: str, info: dict | None = None, preview: int | None = None,
               force: bool = False) -> dict:
    """Match + parse. ``force`` skips the name/path/mime prefilter (live test on a hand-picked sample)."""
    info = info or file_info(path)
    if "head" not in info:
        with open(path, "rb") as f:
            info = {**info, "head": f.read(HEAD)}
    res = {"matched": True, "reasons": [], "errors": [], "outputs": []}
    ok, why = prefilter(defn, info)
    if not ok and not force:
        return {**res, "matched": False, "reasons": why}
    res["reasons"].extend(why if ok else [f"(ignored for this test) {w}" for w in why])
    ok, why = _content_check(defn, info)
    res["reasons"].extend(why)
    if not ok:
        res["matched"] = False
        return res
    try:
        READERS[defn["kind"]](defn, path, info, preview, res)
    except (DefinitionError, paths.PathError, re.error) as e:
        res["errors"].append(str(e))
    if not res["matched"]:
        res["outputs"] = []
    return res


# ------------------------------------------------------------------ artifacts
def provenance(defn: dict) -> dict:
    return {"definition_id": defn["id"], "definition_name": defn.get("name"), "version": defn.get("version"),
            "sha256": defn.get("sha256"), "kind": defn.get("kind"), "scope": defn.get("scope")}


def locator(defn: dict, out_name: str, loc: str) -> str:
    return f"custom:{defn['id']}@v{defn.get('version')}:{out_name}:{loc}"


def to_artifacts(defn: dict, result: dict) -> tuple[list, list, list]:
    """(artifacts, comms, entity tuples) in analyse() format."""
    arts, comms, ents = [], [], []
    prov = provenance(defn)
    for o in result.get("outputs") or []:
        conv = o.get("conversation")
        for r in o.get("records") or []:
            data = dict(r["values"])
            if r.get("raw"):
                data["_raw"] = r["raw"]
            if r.get("all_ts_basis"):
                data["_ts_basis"] = r["all_ts_basis"]
            if r.get("errors"):
                data["_errors"] = r["errors"][:10]
            data["_custom"] = {**prov, "output": o["name"], "artifact_type": o["artifact_type"]}
            typ, cat = o["artifact_type"], o["category"]
            c = r.get("comm")
            title = r.get("title") or ""
            if c and conv:
                typ, cat = "chat.message", "Chat"
                data.update(chat=c["chat"], sender=c["sender"], text=c.get("text") or "", direction=c["direction"],
                            app=defn.get("name"), custom_type=o["artifact_type"])
                title = title or f"{c['sender']}: {(c.get('text') or '')[:120]}"
            if not title:
                title = f"{defn.get('name')} · {o['name']} #{r['n']}"
            idx = len(arts)
            arts.append({"type": typ, "category": cat, "ts": r.get("ts"), "title": title[:300], "data": data,
                         "locator": locator(defn, o["name"], r["locator"])})
            if c:
                comms.append({"channel": c["channel"], "sender": c["sender"], "recipient": c["recipient"],
                              "ts": r.get("ts"), "artifact_index": idx})
            ents.extend(tuple(e) for e in r.get("entities") or [])
    return arts, comms, ents
