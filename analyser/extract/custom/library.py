"""Shared custom-artifact LIBRARY: ``<data_dir>/custom_artifacts/<id>.json`` (one definition per file).

Files can be copied between computers / labs as they are (or via import / export in the UI). Every change is
appended to ``<data_dir>/custom_artifacts/audit.jsonl`` with the definition's version and SHA-256. The example
definitions (examples.py) are seeded once; an example the examiner deletes is not re-created (``.seeded``).
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time

from . import defs as D

_lock = threading.RLock()
AUDIT = "audit.jsonl"
SEEDED = ".seeded"


def lib_dir(create: bool = True) -> str:
    from analyser.runtime import data_dir
    d = os.path.join(data_dir(create), "custom_artifacts")
    if create:
        os.makedirs(d, exist_ok=True)
    return d


def _path(def_id: str) -> str:
    if not D.ID_RE.match(def_id or ""):
        raise KeyError(def_id)
    return os.path.join(lib_dir(), def_id + ".json")


def audit(action: str, actor: str | None, defn: dict | None = None, **extra):
    rec = {"at": D.now_iso(), "actor": actor, "action": action}
    if defn:
        rec.update(id=defn.get("id"), version=defn.get("version"), sha256=defn.get("sha256"))
        if defn.get("kind") == "python":
            rec["code_sha256"] = D.code_sha256(defn)
    rec.update(extra)
    with open(os.path.join(lib_dir(), AUDIT), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def read_audit(limit: int = 500) -> list[dict]:
    p = os.path.join(lib_dir(), AUDIT)
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        lines = f.readlines()[-limit:]
    out = []
    for l in reversed(lines):
        try:
            out.append(json.loads(l))
        except ValueError:
            pass
    return out


def _write(defn: dict):
    p = _path(defn["id"])
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), prefix=".tmp_", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(defn, f, ensure_ascii=False, indent=2)
    os.replace(tmp, p)


def seed():
    """Copy the shipped examples into the library once (never overwrites, never re-creates deleted ones)."""
    from .examples import examples
    d = lib_dir()
    mark = os.path.join(d, SEEDED)
    done = set()
    if os.path.exists(mark):
        try:
            done = set(json.load(open(mark, encoding="utf-8")))
        except (ValueError, OSError):
            done = set()
    changed = False
    with _lock:
        for e in examples():
            if e["id"] in done:
                continue
            done.add(e["id"])
            changed = True
            if os.path.exists(_path(e["id"])):
                continue
            n, errs, _w = D.validate(e)
            if errs:
                continue
            n["scope"] = "library"
            _write(n)
            audit("library.seed_example", None, n)
        if changed:
            with open(mark, "w", encoding="utf-8") as f:
                json.dump(sorted(done), f)


def list_defs() -> list[dict]:
    seed()
    out = []
    for fn in sorted(os.listdir(lib_dir())):
        if not fn.endswith(".json") or fn.startswith("."):
            continue
        try:
            with open(os.path.join(lib_dir(), fn), encoding="utf-8") as f:
                d = json.load(f)
        except (ValueError, OSError) as e:
            out.append({"id": fn[:-5], "name": fn, "scope": "library", "invalid": f"{type(e).__name__}: {e}"})
            continue
        if isinstance(d, dict):
            d["scope"] = "library"
            out.append(d)
    return out


def get(def_id: str) -> dict | None:
    seed()
    try:
        p = _path(def_id)
    except KeyError:
        return None
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        d = json.load(f)
    d["scope"] = "library"
    return d


def prepare(new: dict, old: dict | None, actor: str | None) -> tuple[dict, list, list, bool]:
    """Validate and stamp a definition being saved over ``old``: version +1 when the content (SHA-256) changed,
    created/modified/author kept or set. Python plugins lose their enablement when the code changes."""
    n, errs, warns = D.validate(new)
    if errs:
        return n, errs, warns, False
    now = D.now_iso()
    changed = old is None or old.get("sha256") != n["sha256"]
    if old is not None:
        n["version"] = int(old.get("version") or 1) + (1 if changed else 0)
        n["created"] = old.get("created") or now
        n["author"] = n.get("author") or old.get("author") or (actor or "")
        if old.get("example") and not changed:
            n["example"] = True
        if "enabled" not in new:
            n["enabled"] = bool(old.get("enabled"))
        if n.get("kind") == "python":
            if old.get("code_sha256") != n.get("code_sha256"):
                n["enabled"] = False
                n.pop("plugin_ack", None)
            elif old.get("plugin_ack"):
                n["plugin_ack"] = old["plugin_ack"]
    else:
        n["version"] = int(new.get("version") or 1) if new.get("version") else 1
        n["created"] = new.get("created") or now
        n["author"] = n.get("author") or (actor or "")
    if not changed:
        n["modified"] = old.get("modified") or now
    else:
        n["modified"] = now
        n.pop("example", None)        # an edited example is the examiner's own definition
    if n.get("kind") == "python" and n.get("enabled") and not (n.get("plugin_ack") or {}).get("code_sha256") == n.get("code_sha256"):
        n["enabled"] = False          # enabling a plugin needs the explicit confirmation endpoint
    return n, errs, warns, changed


def save(defn: dict, actor: str | None) -> tuple[dict, list, list]:
    seed()
    with _lock:
        old = get(defn.get("id") or "") if defn.get("id") else None
        n, errs, warns, changed = prepare(defn, old, actor)
        if errs:
            return n, errs, warns
        n["scope"] = "library"
        _write(n)
    audit("library.save" if old else "library.create", actor, n, changed=changed)
    return n, errs, warns


def set_enabled(def_id: str, enabled: bool, actor: str | None, ack: str | None = None) -> dict:
    with _lock:
        d = get(def_id)
        if d is None:
            raise KeyError(def_id)
        if enabled and d.get("kind") == "python":
            if (ack or "").strip() != D.PLUGIN_ACK_TEXT:
                raise PermissionError("Enabling a Python plugin requires the confirmation text")
            d["plugin_ack"] = {"by": actor, "at": D.now_iso(), "code_sha256": D.code_sha256(d)}
        d["enabled"] = bool(enabled)
        _write(d)
    audit("library.enable" if enabled else "library.disable", actor, d)
    return d


def delete(def_id: str, actor: str | None) -> dict:
    with _lock:
        d = get(def_id)
        if d is None:
            raise KeyError(def_id)
        os.remove(_path(def_id))
    audit("library.delete", actor, d)
    return d


def parse_import(text: str) -> list[dict]:
    """A file may hold one definition or a list (export of several)."""
    try:
        obj = json.loads(text)
    except ValueError as e:
        raise ValueError(f"Not a JSON definition file: {e}")
    if isinstance(obj, dict) and isinstance(obj.get("definitions"), list):
        obj = obj["definitions"]
    items = obj if isinstance(obj, list) else [obj]
    if not items or not all(isinstance(x, dict) for x in items):
        raise ValueError("File holds no definition objects")
    return items


def export_name(defn: dict) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", f"{defn.get('id')}-v{defn.get('version')}") + ".json"


def bundle(definitions: list[dict], actor: str | None, source: str) -> dict:
    """Export bundle with integrity data (the importer re-computes every SHA-256)."""
    clean = []
    for d in definitions:
        x = {k: v for k, v in d.items() if k not in ("scope", "plugin_ack", "enabled")}
        x["enabled"] = False                 # never travels enabled: the receiving lab decides
        clean.append(x)
    return {"format": "case-analyser/custom-artifacts-export@1", "exported_at": D.now_iso(), "exported_by": actor,
            "source": source, "definitions": clean,
            "sha256": {d["id"]: d.get("sha256") for d in clean}, "generated": time.time()}
