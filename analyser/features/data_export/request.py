"""Data export request: validation and defaults (contract in docs/validation/data-export.md)."""
from __future__ import annotations

import copy
import hashlib
import json
import os

MODES = ("tree", "category", "deleted", "carved")
SCOPE_KEYS = ("all", "evidence_ids", "item_ids", "search", "tag_ids", "key_evidence", "vpath_prefixes")
DEDUPE = ("none", "hash")
OUTPUT_KINDS = ("folder", "zip")


class RequestError(ValueError):
    pass


def _bool(v, default: bool) -> bool:
    if v is None:
        return default
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


def _ints(v, name: str) -> list[int]:
    if v is None:
        return []
    if not isinstance(v, (list, tuple)):
        v = [v]
    try:
        return sorted({int(x) for x in v})
    except (TypeError, ValueError):
        raise RequestError(f"{name} must be a list of integers")


def _strs(v) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        v = [v]
    return sorted({str(x).strip() for x in v if str(x).strip()})


def _num(v, name: str):
    if v in (None, ""):
        return None
    try:
        return float(v) if isinstance(v, float) or (isinstance(v, str) and "." in v) else int(v)
    except (TypeError, ValueError):
        raise RequestError(f"{name} must be a number")


def default_options(mode: str) -> dict:
    return {
        "include_deleted": True,
        "include_recovered": True,
        "include_carved": mode == "carved",
        "include_slack": mode == "carved",
        "expand_containers": False,
        "category_by": "signature",
        "category_layout": "flat",
        "carved_split_partial": False,
        "carved_duplicates": "skip",
        "app_data": mode == "category",
        "app_data_formats": ["csv", "xlsx", "html"],
        "deleted_db_records": mode == "deleted",
        "restore_timestamps": True,
        "verify_hashes": True,
        "timezone": "Asia/Kolkata",
        "max_path": 0,
        "summary_pdf": True,
    }


def normalise(body: dict | None, need_dest: bool = True) -> dict:
    """Validated request with every default filled in. Raises RequestError (-> HTTP 400)."""
    b = dict(body or {})
    mode = str(b.get("mode") or "").strip().lower()
    if mode not in MODES:
        raise RequestError(f"mode must be one of {', '.join(MODES)}")
    # ---------------------------------------------------------------- scope
    sc = b.get("scope") or {"all": True}
    if not isinstance(sc, dict):
        raise RequestError("scope must be an object")
    keys = [k for k in SCOPE_KEYS if sc.get(k) not in (None, False, [], "")]
    unknown = [k for k in sc if k not in SCOPE_KEYS]
    if unknown:
        raise RequestError(f"Unknown scope key(s): {', '.join(sorted(unknown))}")
    if len(keys) != 1:
        raise RequestError("scope must name exactly one of: " + ", ".join(SCOPE_KEYS))
    k = keys[0]
    if k == "all":
        scope = {"all": True}
    elif k in ("evidence_ids", "item_ids", "tag_ids"):
        scope = {k: _ints(sc[k], k)}
        if not scope[k]:
            raise RequestError(f"scope.{k} is empty")
    elif k == "search":
        if not isinstance(sc["search"], dict):
            raise RequestError("scope.search must be a search request object")
        scope = {"search": sc["search"]}
    elif k == "key_evidence":
        scope = {"key_evidence": True}
    else:
        pre = _strs(sc["vpath_prefixes"])
        if not pre:
            raise RequestError("scope.vpath_prefixes is empty")
        scope = {"vpath_prefixes": pre}
    # ---------------------------------------------------------------- filters
    f = b.get("filters") or {}
    if not isinstance(f, dict):
        raise RequestError("filters must be an object")
    from analyser.api.util import parse_time
    try:
        df = parse_time(f.get("date_from"))
        dt = parse_time(f.get("date_to"), end_of_period=True)
    except (ValueError, TypeError) as e:
        raise RequestError(f"Invalid date filter: {e}")
    dedupe = str(f.get("dedupe") or "none")
    if dedupe not in DEDUPE:
        raise RequestError("filters.dedupe must be 'none' or 'hash'")
    cust = f.get("custodians") or []
    if not isinstance(cust, (list, tuple)):
        cust = [cust]
    filters = {"categories": _strs(f.get("categories")), "date_from": df, "date_to": dt,
               "size_min": _num(f.get("size_min"), "size_min"), "size_max": _num(f.get("size_max"), "size_max"),
               "exts": sorted({str(e).lower().lstrip(".") for e in (f.get("exts") or []) if str(e).strip()}),
               "custodians": sorted({str(c) for c in cust if str(c).strip()}),
               "exclude_known": _bool(f.get("exclude_known"), False), "dedupe": dedupe}
    # ---------------------------------------------------------------- options
    o = b.get("options") or {}
    if not isinstance(o, dict):
        raise RequestError("options must be an object")
    opts = default_options(mode)
    for key, dv in list(opts.items()):
        if key not in o:
            continue
        v = o[key]
        if isinstance(dv, bool):
            opts[key] = _bool(v, dv)
        elif key == "app_data_formats":
            fm = [str(x).lower() for x in (v or [])]
            bad = [x for x in fm if x not in ("csv", "xlsx", "html", "kml")]
            if bad:
                raise RequestError(f"Unknown app data format(s): {', '.join(bad)}")
            opts[key] = sorted(set(fm), key=["csv", "xlsx", "html", "kml"].index)
        elif key == "max_path":
            mp = int(_num(v, "max_path") or 0)
            if mp and mp < 60:
                raise RequestError("options.max_path must be 0 (no limit) or at least 60")
            opts[key] = mp
        else:
            opts[key] = str(v) if v is not None else dv
    if opts["category_by"] not in ("signature", "extension"):
        raise RequestError("options.category_by must be 'signature' or 'extension'")
    if opts["category_layout"] not in ("flat", "keep_path"):
        raise RequestError("options.category_layout must be 'flat' or 'keep_path'")
    if opts["carved_duplicates"] not in ("skip", "mark"):
        raise RequestError("options.carved_duplicates must be 'skip' or 'mark'")
    try:
        from zoneinfo import ZoneInfo
        if opts["timezone"] not in ("UTC", "utc"):
            ZoneInfo(opts["timezone"])
    except Exception:  # noqa: BLE001
        raise RequestError(f"Unknown time zone: {opts['timezone']}")
    # ---------------------------------------------------------------- output
    out = b.get("output") or {}
    if not isinstance(out, dict):
        raise RequestError("output must be an object")
    kind = str(out.get("kind") or "folder")
    if kind not in OUTPUT_KINDS:
        raise RequestError("output.kind must be 'folder' or 'zip'")
    dest = out.get("dest")
    if dest:
        dest = str(dest)
        if not os.path.isabs(dest):
            raise RequestError("output.dest must be an absolute path")
        dest = os.path.normpath(dest)
    elif need_dest:
        raise RequestError("output.dest (absolute folder path) is required")
    split = out.get("split_gb")
    if split not in (None, "", 0):
        split = _num(split, "split_gb")
        if kind != "zip" or split <= 0:
            raise RequestError("output.split_gb needs output.kind 'zip' and a positive size")
    else:
        split = None
    pw = out.get("password")
    if pw in ("", None):
        pw = None
    elif kind != "zip":
        raise RequestError("output.password (AES-256) needs output.kind 'zip'")
    else:
        pw = str(pw)
        if len(pw) < 4:
            raise RequestError("The ZIP password must have at least 4 characters")
    output = {"kind": kind, "dest": dest, "split_gb": split, "password": pw}
    title = str(b.get("title") or "").strip()[:200] or f"Data export ({mode})"
    return {"mode": mode, "scope": scope, "filters": filters, "options": opts, "output": output, "title": title}


def public(req: dict) -> dict:
    """The request without secrets (stored in jobs / history / manifest / audit)."""
    r = copy.deepcopy(req)
    out = r.get("output") or {}
    out["password"] = None
    out["encrypted"] = bool((req.get("output") or {}).get("password"))
    return r


def request_hash(req: dict) -> str:
    """SHA-256 of the planning-relevant part of the request (scope, filters, options, mode, output kind / split /
    encryption)."""
    p = public(req)
    p.pop("title", None)
    (p.get("output") or {}).pop("dest", None)
    return hashlib.sha256(json.dumps(p, sort_keys=True, default=str).encode()).hexdigest()
