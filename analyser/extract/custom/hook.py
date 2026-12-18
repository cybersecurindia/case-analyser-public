"""Ingest-time hook called by analyse() AFTER the built-in parsers (worker process).

Active only when the ingest parent exports a definitions bundle in ``ANALYSER_CUSTOM_ARTIFACTS`` (path of a JSON
file written by analyser.features.custom_artifacts.export_active_bundle). Without it this is a no-op and enabled
definitions are applied by the feature's ingest-finalise hook instead (same engine, same provenance). Never raises:
a failing definition is recorded in the item's meta and never costs the item its built-in parse.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time

ENV = "ANALYSER_CUSTOM_ARTIFACTS"
_cache: dict = {"path": None, "mtime": None, "defs": []}


def active_definitions() -> list[dict]:
    p = os.environ.get(ENV)
    if not p or not os.path.exists(p):
        return []
    try:
        mt = os.path.getmtime(p)
        if _cache["path"] != p or _cache["mtime"] != mt:
            with open(p, encoding="utf-8") as f:
                obj = json.load(f)
            _cache.update(path=p, mtime=mt, defs=[d for d in obj.get("definitions", []) if isinstance(d, dict)])
    except (OSError, ValueError):
        return []
    return _cache["defs"]


def apply(opener, name: str, size: int, ti, opts, a, extra_ents: list) -> None:
    defs = active_definitions()
    if not defs:
        return
    from .engine import file_info, parse_file, prefilter, to_artifacts
    base = {"name": name, "vpath": "", "mime": getattr(ti, "mime", "") or "",
            "category": getattr(ti, "category", "") or "", "size": size}
    todo = [d for d in defs if prefilter(d, base)[0]]
    if not todo:
        return
    fd, tmp = tempfile.mkstemp(prefix="ca_cust_")
    try:
        with os.fdopen(fd, "wb") as out, opener() as src:
            shutil.copyfileobj(src, out, 4 * 1024 * 1024)
        info = file_info(tmp, name=name, mime=base["mime"], category=base["category"], size=size)
        ran = []
        for d in todo:
            t0 = time.monotonic()
            try:
                res = parse_file(d, tmp, info)
            except Exception as e:  # noqa: BLE001
                ran.append({"id": d.get("id"), "error": f"{type(e).__name__}: {str(e)[:200]}"})
                continue
            if not res.get("matched"):
                continue
            arts, comms, ents = to_artifacts(d, res)
            base_i = len(a.artifacts)
            for c in comms:
                c["artifact_index"] += base_i
            a.artifacts.extend(arts)
            a.comms.extend(comms)
            extra_ents.extend(ents)
            ran.append({"id": d.get("id"), "version": d.get("version"), "sha256": d.get("sha256"),
                        "artifacts": len(arts), "errors": res.get("errors")[:5],
                        "seconds": round(time.monotonic() - t0, 3)})
        if ran:
            a.meta["custom_artifacts"] = ran
    except Exception as e:  # noqa: BLE001
        a.meta["custom_artifacts_error"] = f"{type(e).__name__}: {str(e)[:200]}"
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
