"""User-defined carving signatures (like X-Ways 'File Type Signatures' / FTK custom carvers).

A signature is a plain dict (JSON / CSV row)::

    {"name": "Tally backup", "ext": "tbk", "group": "Financial", "header": "54 42 4B ?? 00 01", "header_offset": 0,
     "footer": "", "max_size": 104857600, "end_mode": "max_size", "enabled": true}

* ``header`` hex bytes, ``??`` = any byte (spaces optional); must contain at least 3 fixed bytes in a row (the scanner
  searches the longest fixed run); ``header_offset`` = where the header sits inside the file (default 0).
* ``end_mode``: ``footer`` (end after the first footer; needs ``footer``), ``max_size`` (always max_size bytes or
  the end of the range), ``next_header`` (up to the next occurrence of the same header, else max_size).
* Results: method ``user signature: <name>``; validation ``valid`` only when a footer ended the file (header +
  footer matched, content NOT parsed - stated in the detail), otherwise ``partial``.

Libraries live in ``<data_dir>/carving_signatures.json`` (global, every case on this computer) and
``<case folder>/carving_signatures.json`` (this case only). :func:`library_digest` (SHA-256 of the canonical JSON of the
signatures used) is recorded in the carving report so a run can be reproduced.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re

END_MODES = ("footer", "max_size", "next_header")
GROUPS = ("Documents", "Mail", "Pictures", "Video", "Audio", "Archives", "System", "Financial", "Other")
FIELDS = ("name", "ext", "group", "header", "header_offset", "footer", "max_size", "end_mode", "enabled")
MAX_MAX = 4 << 30
FILE_NAME = "carving_signatures.json"
_HEX = re.compile(r"^(?:[0-9a-fA-F]{2}|\?\?)+$")


def parse_hex(s: str) -> list[int | None]:
    t = re.sub(r"[\s,]+", "", str(s or "")).replace("0x", "")
    if not t or not _HEX.match(t):
        raise ValueError(f"not a hex pattern: {s!r} (use pairs of hex digits, ?? for any byte)")
    return [None if t[i:i + 2] == "??" else int(t[i:i + 2], 16) for i in range(0, len(t), 2)]


def _fmt_hex(p: list[int | None]) -> str:
    return " ".join("??" if b is None else f"{b:02X}" for b in p)


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (name or "").lower()).strip("_")[:40] or "sig"


def validate(sig: dict) -> tuple[dict | None, list[str]]:
    """(normalised signature, errors)."""
    errs: list[str] = []
    s = {k: sig.get(k) for k in FIELDS}
    name = str(s.get("name") or "").strip()
    if not name or len(name) > 80:
        errs.append("name is required (max 80 characters)")
    ext = re.sub(r"[^A-Za-z0-9_-]", "", str(s.get("ext") or "").strip().lstrip("."))[:12].lower()
    if not ext:
        errs.append("extension is required (letters / digits)")
    group = str(s.get("group") or "Other").strip()
    if group not in GROUPS:
        errs.append(f"group must be one of {', '.join(GROUPS)}")
    head: list = []
    try:
        head = parse_hex(s.get("header") or "")
        if len(head) > 64:
            errs.append("header is longer than 64 bytes")
        if len(_longest_fixed(head)[1]) < 3:
            errs.append("header needs at least 3 fixed bytes in a row (else it matches almost everywhere)")
    except ValueError as e:
        errs.append(f"header: {e}")
    foot: list = []
    if str(s.get("footer") or "").strip():
        try:
            foot = parse_hex(s["footer"])
            if None in foot:
                errs.append("footer cannot contain wildcards")
            if len(foot) > 64:
                errs.append("footer is longer than 64 bytes")
        except ValueError as e:
            errs.append(f"footer: {e}")
    try:
        hoff = int(s.get("header_offset") or 0)
        if not 0 <= hoff <= 256:
            errs.append("header offset must be 0..256")
    except (TypeError, ValueError):
        hoff = 0
        errs.append("header offset must be a number")
    try:
        mx = int(s.get("max_size") or 0)
        if not 512 <= mx <= MAX_MAX:
            errs.append(f"max size must be 512 .. {MAX_MAX} bytes")
    except (TypeError, ValueError):
        mx = 0
        errs.append("max size must be a number of bytes")
    mode = str(s.get("end_mode") or ("footer" if foot else "max_size"))
    if mode not in END_MODES:
        errs.append(f"end mode must be one of {', '.join(END_MODES)}")
    if mode == "footer" and not foot:
        errs.append("end mode 'footer' needs a footer")
    en = s.get("enabled")
    enabled = True if en is None else (str(en).lower() not in ("0", "false", "no", "off", ""))
    if errs:
        return None, errs
    return {"name": name, "ext": ext, "group": group, "header": _fmt_hex(head), "header_offset": hoff,
            "footer": _fmt_hex(foot) if foot else "", "max_size": mx, "end_mode": mode, "enabled": enabled}, []


def validate_list(sigs) -> tuple[list[dict], list[str]]:
    out, errs, seen = [], [], set()
    for i, s in enumerate(sigs or []):
        if not isinstance(s, dict):
            errs.append(f"#{i + 1}: not an object")
            continue
        n, e = validate(s)
        if e:
            errs += [f"#{i + 1} ({s.get('name') or 'unnamed'}): {x}" for x in e]
            continue
        k = slug(n["name"])
        if k in seen:
            errs.append(f"#{i + 1}: duplicate name {n['name']!r}")
            continue
        seen.add(k)
        out.append(n)
    return out, errs


def library_digest(sigs: list[dict]) -> str:
    return hashlib.sha256(json.dumps(sigs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# ------------------------------------------------------------------------------------------- import / export
def to_csv(sigs: list[dict]) -> str:
    b = io.StringIO()
    w = csv.DictWriter(b, fieldnames=list(FIELDS), lineterminator="\n")
    w.writeheader()
    for s in sigs:
        w.writerow({k: s.get(k, "") for k in FIELDS})
    return b.getvalue()


def parse_text(text: str) -> list[dict]:
    """JSON (list, or {"signatures": [...]}) or CSV with a header row."""
    t = (text or "").strip()
    if t.startswith("[") or t.startswith("{"):
        d = json.loads(t)
        if isinstance(d, dict):
            d = d.get("signatures") or []
        if not isinstance(d, list):
            raise ValueError("JSON must be a list of signatures")
        return d
    rows = list(csv.DictReader(io.StringIO(t)))
    if rows and "name" not in rows[0]:
        raise ValueError(f"CSV needs a header row with the columns {', '.join(FIELDS)}")
    return rows


# ------------------------------------------------------------------------------------------- storage
def _load(path: str) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return []
    sigs = d.get("signatures") if isinstance(d, dict) else d
    return validate_list(sigs if isinstance(sigs, list) else [])[0]


def _save(path: str, sigs: list[dict]) -> dict:
    sigs, errs = validate_list(sigs)
    if errs:
        raise ValueError("; ".join(errs[:20]))
    doc = {"version": 1, "signatures": sigs, "sha256": library_digest(sigs)}
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=1)
    os.replace(tmp, path)
    return doc


def global_path() -> str:
    from analyser.runtime import data_dir
    return os.path.join(data_dir(True), FILE_NAME)


def case_path(case_dir: str) -> str:
    return os.path.join(case_dir, FILE_NAME)


def load_global() -> list[dict]:
    return _load(global_path())


def load_case(case_dir: str) -> list[dict]:
    return _load(case_path(case_dir))


def save_global(sigs: list[dict]) -> dict:
    return _save(global_path(), sigs)


def save_case(case_dir: str, sigs: list[dict]) -> dict:
    return _save(case_path(case_dir), sigs)


def effective(case_dir: str | None) -> list[dict]:
    """Enabled signatures for a carve run: case entries override global ones of the same name."""
    by: dict = {}
    for s in load_global():
        by[slug(s["name"])] = {**s, "scope": "global"}
    if case_dir:
        for s in load_case(case_dir):
            by[slug(s["name"])] = {**s, "scope": "case"}
    return [by[k] for k in sorted(by) if by[k].get("enabled", True)]


# ------------------------------------------------------------------------------------------- carving
def _longest_fixed(p: list) -> tuple[int, bytes]:
    best, bi, cur, ci = b"", 0, bytearray(), 0
    for i, b in enumerate(p + [None]):
        if b is None:
            if len(cur) > len(best):
                best, bi = bytes(cur), ci
            cur = bytearray()
            ci = i + 1
        else:
            cur.append(b)
    return bi, best


def type_key(sig: dict) -> str:
    return "user:" + slug(sig["name"])


def compile_signatures(sigs: list[dict]) -> list[tuple]:
    """Scanner entries (type, magic, carver, rel_offset): magic is expected at file start + rel_offset."""
    out = []
    for s in sigs or []:
        head = parse_hex(s["header"])
        j, magic = _longest_fixed(head)
        rel = int(s.get("header_offset") or 0) + j
        out.append((type_key(s), magic, _make_carver(s, head, magic, rel), rel))
    return out


def _make_carver(sig: dict, head: list, magic: bytes, rel: int):
    hoff = int(sig.get("header_offset") or 0)
    foot = bytes(b for b in parse_hex(sig["footer"])) if sig.get("footer") else b""
    mx = int(sig["max_size"])
    mode = sig["end_mode"]
    name, ext = sig["name"], sig["ext"]
    typ = type_key(sig)
    method = f"user signature: {name}"

    def carve(r, off, limit, opts):
        h = r.read(off + hoff, len(head))
        if len(h) < len(head) or any(b is not None and h[i] != b for i, b in enumerate(head)):
            return None
        end_max = min(limit, off + mx, r.size)
        start = off + hoff + len(head)
        if mode == "footer" and foot:
            p = r.find(foot, start, end_max)
            if p >= 0:
                return _r(typ, ext, p + len(foot) - off, "valid", method,
                          "header and footer matched; content not validated (user-defined signature)")
            return _r(typ, ext, end_max - off, "partial", method,
                      f"no footer within {mx} bytes / the range: carved to the maximum size")
        if mode == "next_header":
            align = int(opts.get("alignment") or 512)
            p = start
            while True:
                q = r.find(magic, p, end_max + rel)
                if q < 0:
                    break
                fs = q - rel
                if fs > off and (align <= 1 or fs % align == 0):
                    return _r(typ, ext, fs - off, "partial", method,
                              "ends where the next header of the same signature starts")
                p = q + 1
            return _r(typ, ext, end_max - off, "partial", method, "no next header: carved to the maximum size")
        return _r(typ, ext, end_max - off, "partial", method, "fixed size (end mode: maximum size)")
    return carve


def _r(typ, ext, length, v, method, detail):
    return {"type": typ, "ext": ext, "mime": "application/octet-stream", "length": int(length), "validation": v,
            "method": method, "detail": detail}
