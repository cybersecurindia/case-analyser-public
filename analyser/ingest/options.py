"""Ingest options (see docs/ARCHITECTURE.md "Ingest options") and small shared helpers."""
from __future__ import annotations

import os
import re

DEFAULTS = {
    "expand_archives": True,
    "store_natives": True,
    "max_depth": 12,
    "max_members": 100_000,
    "max_expand_bytes": 20 * 1024 ** 3,
    "max_ratio": 200,
    "passwords": [],
    "workers": None,            # None -> os.cpu_count(); 0 -> process in the ingest process (debug)
    "extract_entities": True,
    "thumbnails": True,
    "skip_hashsets": None,      # reserved
}

# Container kinds (TypeInfo.container) that are "plain" containers: they never start a family.
ARCHIVE_KINDS = {"zip", "7z", "rar", "tar", "gzip", "bzip2", "xz"}
STORE_KINDS = {"mbox", "pst"}
# Containers whose children are attachments/embedded objects of a document.
DOC_CONTAINER_KINDS = {"eml", "msg", "office"}

INLINE_MAX = 32 * 1024 * 1024         # child bytes returned inline up to this size
INLINE_TOTAL_MAX = 64 * 1024 * 1024   # per result; beyond -> spill to temp files
MIN_RATIO_ALLOWANCE = 1024 * 1024     # members below 1 MiB are never ratio-limited


def normalise_options(options: dict | None) -> dict:
    o = dict(DEFAULTS)
    for k, v in (options or {}).items():
        if v is not None or k in ("workers",):
            o[k] = v
    o["passwords"] = [str(p) for p in (o.get("passwords") or []) if p is not None and str(p) != ""]
    for k in ("max_depth", "max_members", "max_expand_bytes"):
        o[k] = int(o[k])
    o["max_ratio"] = float(o["max_ratio"])
    for k in ("expand_archives", "store_natives", "extract_entities", "thumbnails"):
        o[k] = bool(o[k])
    w = o.get("workers")
    o["workers"] = (os.cpu_count() or 2) if w is None else max(0, int(w))
    if os.name == "nt":
        o["workers"] = min(o["workers"], 61)  # ProcessPoolExecutor limit on Windows
    return o


def fs_path(p: str) -> str:
    """Return a path usable for file-system calls (Windows long-path prefix)."""
    if os.name == "nt":
        p = os.path.abspath(p)
        if p.startswith("\\\\?\\"):
            return p
        if p.startswith("\\\\"):
            return "\\\\?\\UNC\\" + p[2:]
        return "\\\\?\\" + p
    return p


_BAD = re.compile(r'[\x00-\x1f\\/:*?"<>|]+')


def safe_name(name: str, maxlen: int = 120) -> str:
    """Sanitise one path component (no separators, no control chars)."""
    s = _BAD.sub("-", name or "").strip().strip(".")
    s = re.sub(r"\s+", " ", s)
    if len(s) > maxlen:
        root, dot, ext = s.rpartition(".")
        if dot and 0 < len(ext) <= 10:
            s = root[: maxlen - len(ext) - 1].rstrip() + "." + ext
        else:
            s = s[:maxlen].rstrip()
    return s or "unnamed"


def clean_member_path(p: str) -> str:
    """Normalise an archive member path: '/' separators, no '..', no leading '/', sanitised parts."""
    p = (p or "").replace("\\", "/")
    parts = [x for x in p.split("/") if x not in ("", ".", "..")]
    parts = [safe_name(x, 200) for x in parts]
    return "/".join(parts)


def file_ext(name: str) -> str:
    base = name.rsplit("/", 1)[-1]
    if "." not in base.strip("."):
        return ""
    ext = base.rsplit(".", 1)[-1].lower()
    return ext if 0 < len(ext) <= 12 and " " not in ext else ""
