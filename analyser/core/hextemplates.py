"""Hex-viewer data-structure templates (X-Ways-style "template" view): decode bytes at an offset into named,
byte-aligned fields. READ-ONLY: templates only interpret bytes, they never change anything.

Templates are DATA (JSON), not code - built-ins in ``analyser/data/hex_templates/*.json``, user templates in
``<data_dir>/hex_templates/<id>.json`` (same format; add your own by saving a JSON file there or through the UI).

Template::

    {"id": "mbr", "name": "MBR", "category": "Partitions", "endian": "little", "max_size": 512,
     "description": "...", "fields": [FIELD, ...]}

FIELD (all keys optional except name/type; ``offset`` defaults to "right after the previous field")::

    {"name": "Bytes per sector", "type": "u16", "offset": 11, "unit": "bytes",
     "expect": 512, "enum": {"7": "NTFS"}, "flags": {"0x80": "bootable"}, "note": "..."}
    {"name": "OEM", "type": "ascii", "size": 8}                 # ascii / utf16le / utf16be / bytes: need size
    {"name": "Name", "type": "ascii", "size": "{Name length}"}  # sizes / offsets / counts may be expressions
    {"name": "Partition", "group": {"count": 4, "stride": 16, "fields": [...]}}       # repeated block
    {"name": "Segment", "loop": {"fields": [...], "stride": "{Length}+2", "max": 64,
                                 "until": {"field": "Marker", "in": [65498, 65497]}}} # chained records

Types: u8 u16 u32 u64 i8 i16 i32 i64 (suffix ``be``/``le`` overrides the template endian), ascii, utf16le,
utf16be, bytes, guid (mixed-endian, Microsoft), uuid (big-endian), filetime (u64, 100 ns since 1601), unix32,
unix64ns (APFS), hfstime (u32 BE, s since 1904), fatdate, fattime, fatdatetime (u32: time low, date high),
chs (3 bytes cylinder/head/sector), ipv4.
Expressions: integers (decimal / 0x hex), ``{Field name}`` (latest value of an earlier field; inside a group or
loop the current iteration's fields win), + - * / % and parentheses.
"""
from __future__ import annotations

import datetime as _dt
import glob
import json
import os
import re
import struct
import uuid

MAX_TEMPLATE_SIZE = 1 << 20
MAX_FIELDS = 5000
INT_TYPES = {"u8": ("B", 1), "u16": ("H", 2), "u32": ("I", 4), "u64": ("Q", 8),
             "i8": ("b", 1), "i16": ("h", 2), "i32": ("i", 4), "i64": ("q", 8)}
FIXED = {"guid": 16, "uuid": 16, "filetime": 8, "unix32": 4, "unix64ns": 8, "hfstime": 4, "fatdate": 2,
         "fattime": 2, "fatdatetime": 4, "chs": 3, "ipv4": 4}
SIZED = ("ascii", "utf16le", "utf16be", "bytes")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
BUILTIN_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "hex_templates")


class TemplateError(ValueError):
    pass


# ------------------------------------------------------------------------------------------------ expressions
_TOK = re.compile(r"\s*(?:(0x[0-9a-fA-F]+|\d+)|(\{[^{}]+\})|([-+*/%()]))")


def eval_expr(expr, env: dict) -> int:
    """Integer expression with {Field} references. No Python eval."""
    if isinstance(expr, bool):
        raise TemplateError("boolean is not a number")
    if isinstance(expr, int):
        return expr
    s = str(expr)
    toks = []
    pos = 0
    while pos < len(s):
        m = _TOK.match(s, pos)
        if not m or m.end() == pos:
            if s[pos:].strip() == "":
                break
            raise TemplateError(f"bad expression {s!r} at {pos}")
        num, ref, op = m.groups()
        if num:
            toks.append(int(num, 0))
        elif ref:
            name = ref[1:-1].strip()
            if name not in env:
                raise TemplateError(f"expression {s!r}: field {name!r} not decoded yet")
            v = env[name]
            if not isinstance(v, int):
                raise TemplateError(f"expression {s!r}: field {name!r} is not a number")
            toks.append(v)
        else:
            toks.append(op)
        pos = m.end()
    i = 0

    def peek():
        return toks[i] if i < len(toks) else None

    def take():
        nonlocal i
        t = toks[i]
        i += 1
        return t

    def factor():
        t = peek()
        if t == "(":
            take()
            v = add()
            if take() != ")":
                raise TemplateError(f"bad expression {s!r}: missing )")
            return v
        if t == "-":
            take()
            return -factor()
        if isinstance(t, int):
            return take()
        raise TemplateError(f"bad expression {s!r}")

    def mul():
        v = factor()
        while peek() in ("*", "/", "%"):
            op = take()
            r = factor()
            if op == "*":
                v *= r
            elif r == 0:
                raise TemplateError(f"expression {s!r}: division by zero")
            else:
                v = v // r if op == "/" else v % r
        return v

    def add():
        v = mul()
        while peek() in ("+", "-"):
            op = take()
            r = mul()
            v = v + r if op == "+" else v - r
        return v
    if not toks:
        raise TemplateError("empty expression")
    v = add()
    if i != len(toks):
        raise TemplateError(f"bad expression {s!r}: trailing tokens")
    return v


# ------------------------------------------------------------------------------------------------ validation
def validate(t: dict) -> list[str]:
    """Structural errors of a template (empty list = valid)."""
    errs: list[str] = []
    if not isinstance(t, dict):
        return ["template must be a JSON object"]
    if not isinstance(t.get("id"), str) or not ID_RE.match(t["id"]):
        errs.append("id: lower-case letters, digits, '_', '-', '.' (max 64)")
    if not isinstance(t.get("name"), str) or not t["name"].strip():
        errs.append("name is required")
    if t.get("endian", "little") not in ("little", "big"):
        errs.append("endian must be 'little' or 'big'")
    ms = t.get("max_size", 4096)
    if not isinstance(ms, int) or not 1 <= ms <= MAX_TEMPLATE_SIZE:
        errs.append(f"max_size must be 1..{MAX_TEMPLATE_SIZE}")
    if not isinstance(t.get("fields"), list) or not t["fields"]:
        errs.append("fields must be a non-empty list")
    else:
        _validate_fields(t["fields"], "fields", errs, 0)
    return errs


def _validate_fields(fields, where, errs, depth):
    if depth > 4:
        errs.append(f"{where}: nesting too deep")
        return
    for i, f in enumerate(fields):
        w = f"{where}[{i}]"
        if not isinstance(f, dict) or not isinstance(f.get("name"), str) or not f["name"]:
            errs.append(f"{w}: needs a name")
            continue
        w = f"{where}[{i}] {f['name']!r}"
        if "group" in f or "loop" in f:
            g = f.get("group") or f.get("loop")
            if not isinstance(g, dict) or not isinstance(g.get("fields"), list) or not g["fields"]:
                errs.append(f"{w}: group/loop needs fields")
                continue
            if "group" in f and "count" not in g:
                errs.append(f"{w}: group needs count")
            if "loop" in f and "stride" not in g:
                errs.append(f"{w}: loop needs stride")
            _validate_fields(g["fields"], w, errs, depth + 1)
            continue
        typ = f.get("type")
        base = _base_type(typ) if isinstance(typ, str) else None
        if base is None:
            errs.append(f"{w}: unknown type {typ!r}")
        elif base in SIZED and "size" not in f:
            errs.append(f"{w}: type {typ} needs size")
        for k in ("enum", "flags"):
            if k in f and not isinstance(f[k], dict):
                errs.append(f"{w}: {k} must be an object")


def _base_type(typ: str) -> str | None:
    t = typ.lower()
    if t in INT_TYPES or t in FIXED or t in SIZED:
        return t
    if t[-2:] in ("be", "le") and t[:-2] in INT_TYPES:
        return t
    return None


# ------------------------------------------------------------------------------------------------ decoding
def _int_fmt(typ: str, endian: str) -> tuple[str, int, bool]:
    t = typ.lower()
    e = endian
    if t[-2:] in ("be", "le") and t[:-2] in INT_TYPES:
        e = "big" if t[-2:] == "be" else "little"
        t = t[:-2]
    ch, n = INT_TYPES[t]
    return ("<" if e == "little" else ">") + ch, n, t.startswith("i")


def _iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    try:
        return _dt.datetime.fromtimestamp(ts, _dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3] + " UTC"
    except (OverflowError, OSError, ValueError):
        return None


def _fat_date(v: int) -> str | None:
    d, m, y = v & 0x1F, (v >> 5) & 0xF, 1980 + (v >> 9)
    return f"{y:04d}-{m:02d}-{d:02d}" if 1 <= m <= 12 and 1 <= d <= 31 else None


def _fat_time(v: int) -> str | None:
    s, mi, h = (v & 0x1F) * 2, (v >> 5) & 0x3F, v >> 11
    return f"{h:02d}:{mi:02d}:{s:02d}" if h < 24 and mi < 60 and s < 60 else None


def decode_value(typ: str, raw: bytes, endian: str):
    """(value, display) for one field."""
    t = typ.lower()
    if t in INT_TYPES or (t[-2:] in ("be", "le") and t[:-2] in INT_TYPES):
        fmt, _n, _signed = _int_fmt(t, endian)
        v = struct.unpack(fmt, raw)[0]
        return v, f"{v:,}" if v >= 0 else str(v)
    if t == "ascii":
        s = raw.split(b"\0")[0].decode("latin-1")
        return s, repr(s)[1:-1]
    if t in ("utf16le", "utf16be"):
        s = raw.decode("utf-16-le" if t == "utf16le" else "utf-16-be", "replace").split("\0")[0]
        return s, s
    if t == "bytes":
        return raw.hex(), raw.hex(" ") if len(raw) <= 64 else raw[:64].hex(" ") + " ..."
    if t == "guid":
        u = str(uuid.UUID(bytes_le=raw))
        return u, u
    if t == "uuid":
        u = str(uuid.UUID(bytes=raw))
        return u, u
    e = "<" if endian == "little" else ">"
    if t == "filetime":
        v = struct.unpack(e + "Q", raw)[0]
        return v, (_iso((v - 116444736000000000) / 1e7) if v else "not set") or f"{v} (out of range)"
    if t == "unix32":
        v = struct.unpack(e + "I", raw)[0]
        return v, (_iso(float(v)) if v else "not set") or str(v)
    if t == "unix64ns":
        v = struct.unpack(e + "Q", raw)[0]
        return v, (_iso(v / 1e9) if v else "not set") or str(v)
    if t == "hfstime":
        v = struct.unpack(">I", raw)[0]
        return v, (_iso(float(v - 2082844800)) if v else "not set") or str(v)
    if t == "fatdate":
        v = struct.unpack("<H", raw)[0]
        return v, _fat_date(v) or f"{v:#06x} (invalid date)"
    if t == "fattime":
        v = struct.unpack("<H", raw)[0]
        return v, _fat_time(v) or f"{v:#06x} (invalid time)"
    if t == "fatdatetime":
        v = struct.unpack("<I", raw)[0]
        d, tm = _fat_date(v >> 16), _fat_time(v & 0xFFFF)
        return v, f"{d} {tm}" if d and tm else f"{v:#010x} (invalid)"
    if t == "chs":
        h, s, c = raw[0], raw[1] & 0x3F, ((raw[1] & 0xC0) << 2) | raw[2]
        return c * 10000 + h * 100 + s, f"C {c} / H {h} / S {s}"
    if t == "ipv4":
        return ".".join(str(x) for x in raw), ".".join(str(x) for x in raw)
    raise TemplateError(f"unknown type {typ}")


def _size_of(f: dict, env: dict) -> int:
    t = f["type"].lower()
    if t in INT_TYPES or (t[-2:] in ("be", "le") and t[:-2] in INT_TYPES):
        return _int_fmt(t, "little")[1]
    if t in FIXED:
        return FIXED[t]
    return max(0, eval_expr(f["size"], env))


def _keyed(mapping: dict, v) -> str | None:
    for k, label in mapping.items():
        try:
            if (int(k, 0) if isinstance(k, str) else int(k)) == v:
                return str(label)
        except (TypeError, ValueError):
            if str(k) == str(v):
                return str(label)
    return None


def _flags(mapping: dict, v: int) -> list[str]:
    out = []
    for k, label in mapping.items():
        try:
            bit = int(k, 0) if isinstance(k, str) else int(k)
        except (TypeError, ValueError):
            continue
        if bit and v & bit == bit:
            out.append(str(label))
    return out


class _Ctx:
    def __init__(self, data: bytes, base: int, endian: str):
        self.data, self.base, self.endian = data, base, endian
        self.out: list[dict] = []
        self.errors: list[str] = []
        self.env: dict = {}


def _decode_fields(ctx: _Ctx, fields: list, start: int, depth: int, prefix: str, env: dict) -> int:
    """Decode ``fields`` from relative offset ``start``; returns the end offset."""
    pos = start
    for f in fields:
        if len(ctx.out) >= MAX_FIELDS:
            ctx.errors.append(f"stopped after {MAX_FIELDS} fields")
            return pos
        name = f["name"]
        try:
            if "offset" in f:
                off = eval_expr(f["offset"], env)
                pos = off if depth == 0 or f.get("absolute") else start + off
        except TemplateError as e:
            ctx.out.append({"name": prefix + name, "depth": depth, "offset": ctx.base + pos, "size": 0,
                            "error": str(e)})
            continue
        if "group" in f or "loop" in f:
            pos = _decode_repeat(ctx, f, pos, depth, prefix, env)
            continue
        try:
            size = _size_of(f, env)
        except TemplateError as e:
            ctx.out.append({"name": prefix + name, "depth": depth, "offset": ctx.base + pos, "size": 0,
                            "error": str(e)})
            continue
        if size > MAX_TEMPLATE_SIZE:
            size = MAX_TEMPLATE_SIZE
        row = {"name": prefix + name, "depth": depth, "offset": ctx.base + pos, "size": size, "type": f["type"]}
        raw = ctx.data[pos:pos + size] if pos >= 0 else b""
        if len(raw) < size:
            row["error"] = "beyond the end of the data"
            ctx.out.append(row)
            pos += size
            continue
        try:
            v, disp = decode_value(f["type"], raw, f.get("endian", ctx.endian))
        except (struct.error, TemplateError, ValueError) as e:
            row["error"] = str(e)
            ctx.out.append(row)
            pos += size
            continue
        if isinstance(v, int) and f.get("type", "").lower() not in ("filetime", "unix32", "unix64ns", "hfstime",
                                                                    "fatdate", "fattime", "fatdatetime", "chs"):
            if f.get("hex") or "flags" in f:
                disp = f"{v:#x}" + (f" ({v:,})" if v > 9 else "")
        if "enum" in f:
            lab = _keyed(f["enum"], v)
            disp = f"{disp} = {lab}" if lab else f"{disp} (unknown value)"
        if "flags" in f and isinstance(v, int):
            fl = _flags(f["flags"], v)
            disp = f"{disp}: {', '.join(fl)}" if fl else f"{disp}: (none)"
        if f.get("unit"):
            disp = f"{disp} {f['unit']}"
        row["value"] = v if isinstance(v, (int, str)) else str(v)
        row["display"] = disp
        row["raw"] = raw[:64].hex(" ")
        if "expect" in f:
            exp = f["expect"]
            ok = (v == exp) or (isinstance(exp, list) and v in exp) or \
                (isinstance(exp, str) and isinstance(v, int) and _safe_int(exp) == v)
            row["ok"] = bool(ok)
        if f.get("note"):
            row["note"] = f["note"]
        ctx.out.append(row)
        env[name] = v
        ctx.env[name] = v
        pos += size
    return pos


def _safe_int(s):
    try:
        return int(s, 0)
    except (TypeError, ValueError):
        return None


def _decode_repeat(ctx: _Ctx, f: dict, pos: int, depth: int, prefix: str, env: dict) -> int:
    is_group = "group" in f
    g = f["group"] if is_group else f["loop"]
    name = f["name"]
    try:
        count = eval_expr(g["count"], env) if is_group else int(g.get("max", 256))
    except TemplateError as e:
        ctx.out.append({"name": prefix + name, "depth": depth, "offset": ctx.base + pos, "size": 0, "error": str(e)})
        return pos
    count = max(0, min(count, int(g.get("max", 4096))))
    start = pos
    end = pos
    for i in range(count):
        local = dict(env)
        hdr = {"name": f"{prefix}{name} {i + (g.get('first', 1))}", "depth": depth, "offset": ctx.base + pos,
               "size": 0, "group": True}
        ctx.out.append(hdr)
        if pos >= len(ctx.data):
            hdr["error"] = "beyond the end of the data"
            break
        e = _decode_fields(ctx, g["fields"], pos, depth + 1, "", local)
        try:
            stride = eval_expr(g["stride"], local) if "stride" in g else e - pos
        except TemplateError as ex:
            hdr["error"] = str(ex)
            break
        hdr["size"] = max(stride, e - pos) if stride > 0 else e - pos
        end = max(end, pos + hdr["size"])
        if not is_group:
            u = g.get("until")
            if u:
                v = local.get(u.get("field"))
                if ("in" in u and v in u["in"]) or ("eq" in u and v == u["eq"]):
                    break
        if stride <= 0:
            if not is_group:
                hdr["error"] = "loop stride is not positive: stopped"
            break
        pos += stride
    for k, v in env.items():
        ctx.env.setdefault(k, v)
    return max(end, start)


def apply(t: dict, data: bytes, base: int = 0) -> dict:
    """Decode ``data`` (bytes starting at absolute offset ``base``) with template ``t``."""
    errs = validate(t)
    if errs:
        raise TemplateError("; ".join(errs))
    ctx = _Ctx(data, base, t.get("endian", "little"))
    end = _decode_fields(ctx, t["fields"], 0, 0, "", {})
    bad = [r["name"] for r in ctx.out if r.get("ok") is False]
    return {"template": {k: t.get(k) for k in ("id", "name", "category", "description", "version")},
            "base": base, "length": max(0, end), "fields": ctx.out, "errors": ctx.errors,
            "mismatches": bad, "matches": not bad,
            "notice": "Template view: an interpretation of the bytes at this offset (investigative aid). It does "
                      "not prove the bytes ARE this structure - check the expected values (signatures)."}


# ------------------------------------------------------------------------------------------------ library
def user_dir(create: bool = False) -> str:
    from analyser.runtime import data_dir
    d = os.path.join(data_dir(create), "hex_templates")
    if create:
        os.makedirs(d, exist_ok=True)
    return d


def _load_dir(d: str, source: str) -> list[dict]:
    out = []
    for p in sorted(glob.glob(os.path.join(d, "*.json"))):
        try:
            with open(p, encoding="utf-8") as fh:
                t = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(t, dict) and not validate(t):
            t = dict(t, source=source)
            out.append(t)
    return out


def all_templates() -> list[dict]:
    """Built-ins first, then user templates (a user template cannot shadow a built-in id)."""
    builtin = _load_dir(BUILTIN_DIR, "built-in")
    ids = {t["id"] for t in builtin}
    try:
        user = [t for t in _load_dir(user_dir(False), "user") if t["id"] not in ids]
    except Exception:  # noqa: BLE001
        user = []
    return builtin + user


def get_template(tid: str) -> dict | None:
    return next((t for t in all_templates() if t["id"] == tid), None)


def save_user_template(t: dict) -> str:
    errs = validate(t)
    if errs:
        raise TemplateError("; ".join(errs))
    if any(b["id"] == t["id"] for b in _load_dir(BUILTIN_DIR, "built-in")):
        raise TemplateError(f"id {t['id']!r} is a built-in template; choose another id")
    t = {k: v for k, v in t.items() if k != "source"}
    p = os.path.join(user_dir(True), t["id"] + ".json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(t, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, p)
    return p


def delete_user_template(tid: str) -> bool:
    if not ID_RE.match(tid or ""):
        return False
    p = os.path.join(user_dir(False), tid + ".json")
    if os.path.isfile(p):
        os.remove(p)
        return True
    return False
