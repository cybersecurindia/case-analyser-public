"""Native content access: case store (CAS) first, original source path as fallback."""
from __future__ import annotations

import os
import re

from fastapi import HTTPException

from analyser.core.case import Case

READ_BLOCK = 1024 * 1024


def source_path(con, row) -> str | None:
    """Original on-disk path of a real (non-nested) file, if its evidence source is reachable."""
    vpath = row["vpath"] or ""
    if "!/" in vpath or (row["archive_depth"] or 0) > 0:
        return None
    ev = con.execute("SELECT source_root FROM evidence WHERE id=?", (row["evidence_id"],)).fetchone()
    if not ev or not ev[0]:
        return None
    m = re.match(r"^ev\d+:/(.*)$", vpath)
    if not m:
        return None
    root = os.path.abspath(ev[0])
    rel = m.group(1)
    p = os.path.abspath(os.path.join(root, *[x for x in rel.split("/") if x])) if rel else root
    if p != root and not p.startswith(root.rstrip("\\/") + os.sep):
        return None
    if os.path.isfile(p):
        return p
    if os.path.isfile(root) and not rel:  # evidence was a single file
        return root
    return None


def locate(case: Case, row) -> tuple[str, str, int] | None:
    """('cas', sha256, size) | ('file', path, size) | None."""
    sha = row["sha256"]
    if row["stored"] and sha and case.cas.has(sha):
        return "cas", sha, case.cas.size(sha)
    p = source_path(case.db, row)
    if p:
        return "file", p, os.path.getsize(p)
    return None


def require(case: Case, row) -> tuple[str, str, int]:
    if row["is_dir"]:
        raise HTTPException(404, "Folders have no content")
    src = locate(case, row)
    if src is None:
        if row["stored"]:
            raise HTTPException(404, "Content missing from the case store")
        raise HTTPException(404, "Native content was not stored in the case (index-only ingest) and the "
                                 "original source is not reachable")
    return src


def iter_range(case_path: str, src: tuple[str, str, int], start: int, end: int):
    """Generator of bytes [start, end). Opens its own connection (safe after request returns)."""
    kind, ref, _ = src
    if kind == "cas":
        c = Case(case_path, readonly=True)
        try:
            yield from c.cas.iter_chunks(ref, start, end)
        finally:
            c.close()
    else:
        with open(ref, "rb") as f:
            f.seek(start)
            left = end - start
            while left > 0:
                b = f.read(min(READ_BLOCK, left))
                if not b:
                    break
                left -= len(b)
                yield b


def read_range(case: Case, src, start: int, end: int) -> bytes:
    kind, ref, _ = src
    if kind == "cas":
        return case.cas.read(ref, start, end)
    with open(ref, "rb") as f:
        f.seek(start)
        return f.read(max(0, end - start))


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Single 'bytes=' range -> (start, end_exclusive). None = no/ignored range. Raises 416."""
    if not header:
        return None
    m = re.match(r"^\s*bytes\s*=\s*(\d*)\s*-\s*(\d*)\s*$", header)
    if not m:
        return None  # multi-range or garbage: serve full content (RFC allows ignoring)
    a, b = m.group(1), m.group(2)
    if a == "" and b == "":
        return None
    if a == "":
        n = int(b)
        if n == 0:
            raise HTTPException(416, "Range not satisfiable", headers={"Content-Range": f"bytes */{size}"})
        return max(0, size - n), size
    start = int(a)
    end = size if b == "" else min(int(b) + 1, size)
    if start >= size or start >= end:
        raise HTTPException(416, "Range not satisfiable", headers={"Content-Range": f"bytes */{size}"})
    return start, end


def safe_filename(name: str, limit: int = 150) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name or "").strip(" .")
    if not s:
        s = "file"
    if len(s) > limit:
        root, ext = os.path.splitext(s)
        s = root[: max(1, limit - len(ext))] + ext
    return s
