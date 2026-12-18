"""Worker-side processing of one object (runs in a pool process; never touches the DB).

process_task(task) -> result dict. Must be a picklable top-level function
(Windows uses the 'spawn' start method).

task = {
  "tid": int, "item_id": int, "name": str,
  "path": str | None, "data": bytes | None,       # the object's bytes: real/temp file or inline
  "depth": int,                                   # archive_depth of the item
  "budget": int,                                  # remaining max_expand_bytes for its top-level file
  "opts": dict, "tmp_dir": str,
}
"""
from __future__ import annotations

import dataclasses
import hashlib
import os
import time
import traceback

from .containers import ChildSink, LimitReached, Source, expand
from .options import ARCHIVE_KINDS, STORE_KINDS, file_ext

HEAD = 64 * 1024
_AOPTS_CACHE: dict = {}


_AOPTS_KEYS = ("passwords", "extract_entities", "thumbnails", "max_text_chars",
               "ocr", "ocr_images", "ocr_max_pages", "ocr_timeout", "ocr_langs", "ocr_engine")


def _aopts(opts: dict):
    from analyser.extract import AnalyseOptions
    key = tuple((k, tuple(opts[k]) if isinstance(opts.get(k), list) else opts.get(k)) for k in _AOPTS_KEYS)
    ao = _AOPTS_CACHE.get(key)
    if ao is None:
        fields = {f.name for f in dataclasses.fields(AnalyseOptions)} if dataclasses.is_dataclass(AnalyseOptions) else set()
        kw = {}
        for k in _AOPTS_KEYS:
            if k in opts and (not fields or k in fields):
                kw[k] = opts[k]
        ao = AnalyseOptions(**kw)
        _AOPTS_CACHE[key] = ao
    return ao


def _hash(src: Source) -> tuple[int, str, str, str, bytes]:
    md5, sha1, sha256 = hashlib.md5(), hashlib.sha1(), hashlib.sha256()
    if src.data is not None:
        d = src.data
        md5.update(d)
        sha1.update(d)
        sha256.update(d)
        return len(d), md5.hexdigest(), sha1.hexdigest(), sha256.hexdigest(), bytes(d[:HEAD])
    size = 0
    head = b""
    with open(src.path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            if size < HEAD:
                head += b[: HEAD - size]
            size += len(b)
            md5.update(b)
            sha1.update(b)
            sha256.update(b)
    return size, md5.hexdigest(), sha1.hexdigest(), sha256.hexdigest(), head


def _ti_dict(ti) -> dict:
    if dataclasses.is_dataclass(ti):
        return dataclasses.asdict(ti)
    return {k: getattr(ti, k, None) for k in ("mime", "category", "ext", "container", "ext_mismatch", "encrypted")}


def _an_dict(an) -> dict:
    if an is None:
        return {}
    if dataclasses.is_dataclass(an):
        return {f.name: getattr(an, f.name) for f in dataclasses.fields(an)}
    return dict(vars(an))


def process_task(task: dict) -> dict:
    t0 = time.perf_counter()
    res = {"tid": task["tid"], "item_id": task["item_id"], "error": None, "children": [],
           "container_status": None, "container_detail": None}
    try:
        from analyser.extract import analyse, sniff
        opts = task["opts"]
        name = task["name"]
        if task.get("locator") is not None:     # item inside a disk image: streamed through its locator
            from .image_ingest import hash_located
            src, size, md5, sha1, sha256, head = hash_located(task)
            res.update(size=size, md5=md5, sha1=sha1, sha256=sha256)
            if task.get("return_native") and src.data is not None:
                res["native"] = src.data
            if task.get("mode") == "hash":      # listed-only item: hashes only, no content processing
                res["hash_only"] = True
                res["secs"] = time.perf_counter() - t0
                return res
        else:
            src = Source(path=task.get("path"), data=task.get("data"))
            size, md5, sha1, sha256, head = _hash(src)
            res.update(size=size, md5=md5, sha1=sha1, sha256=sha256)
        opener = src.open
        try:
            ti = sniff(head, name, opener)
        except Exception as e:  # sniff must not kill the item
            from analyser.extract import TypeInfo
            ti = TypeInfo(ext=file_ext(name))
            res["error"] = f"sniff: {type(e).__name__}: {e}"
        res["ti"] = _ti_dict(ti)
        kind = getattr(ti, "container", None)
        if kind in ARCHIVE_KINDS or kind in STORE_KINDS:
            res["an"] = {}  # pure containers carry no own text: their members are analysed
        else:
            try:
                an = analyse(opener, name, size, ti, _aopts(opts))
                res["an"] = _an_dict(an)
            except Exception as e:
                res["an"] = {"status": "error", "status_detail": f"analyse: {type(e).__name__}: {e}"}
        if kind and opts.get("expand_archives", True):
            if task["depth"] >= opts["max_depth"]:
                res["container_status"] = "limit"
                res["container_detail"] = f"max_depth ({opts['max_depth']}) reached; not expanded"
            else:
                sink = ChildSink(task["tmp_dir"], opts, int(task.get("budget", opts["max_expand_bytes"])), size)
                try:
                    if hasattr(src, "materialise"):   # large container inside a disk image: tools need a path
                        src.materialise()
                    expand(kind, src, sink, name)
                except LimitReached:
                    pass
                except Exception as e:
                    sink.set_status("encrypted" if _is_pw_error(e) else "corrupt",
                                    f"{type(e).__name__}: {str(e)[:300]}")
                res["children"] = sink.children
                res["container_status"] = sink.status
                res["container_detail"] = sink.detail
                res["expanded"] = sink.expanded
                if sink.item_meta:
                    res["an"]["meta"] = {**(res["an"].get("meta") or {}), **sink.item_meta}
    except Exception as e:
        res["error"] = f"{type(e).__name__}: {e}"
        res["traceback"] = traceback.format_exc(limit=6)[-2000:]
    finally:
        rel = getattr(locals().get("src"), "release", None)
        if callable(rel):
            rel()
    res["secs"] = time.perf_counter() - t0
    return res


def _is_pw_error(e: Exception) -> bool:
    s = (type(e).__name__ + " " + str(e)).lower()
    return "password" in s or "encrypted" in s


def placeholder_typeinfo(name: str) -> dict:
    """TypeInfo for a member that has no content (limit/encrypted): sniff by name only."""
    try:
        from analyser.extract import sniff
        return _ti_dict(sniff(b"", name, None))
    except Exception:
        return {"mime": "application/octet-stream", "category": "Unknown", "ext": file_ext(name),
                "container": None, "ext_mismatch": False, "encrypted": False}
