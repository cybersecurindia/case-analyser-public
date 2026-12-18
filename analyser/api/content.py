"""Native content access: case store (CAS) first, original source path as fallback, and for items of a disk image
whose native was not copied into the case (listed-only system files, store_natives_profile 'user'/'none') the image
itself, read through the item's file-system locator (fs_meta.locator -> analyser.ingest.image_ingest.open_locator).
Content read that way is labelled "read from the image, not stored in the case" (content_source())."""
from __future__ import annotations

import json
import os
import re
import sqlite3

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
    from analyser.ingest.file_evidence import source_base
    root = os.path.abspath(source_base(con, row["evidence_id"], ev[0]))   # single-file evidence: its folder
    rel = m.group(1)
    p = os.path.abspath(os.path.join(root, *[x for x in rel.split("/") if x])) if rel else root
    if p != root and not p.startswith(root.rstrip("\\/") + os.sep):
        return None
    if os.path.isfile(p):
        return p
    if os.path.isfile(root) and not rel:  # evidence was a single file
        return root
    return None


IMAGE_LABEL = "read from the image, not stored in the case"


def _get(row, k):
    try:
        return row[k]
    except (IndexError, KeyError):
        return None


def image_source(con, row) -> dict | None:
    """{locator, image_path, available, options} for a top-level item of a disk image, else None."""
    vpath = _get(row, "vpath") or ""
    if "!/" in vpath or (_get(row, "archive_depth") or 0) > 0 or _get(row, "id") is None:
        return None
    try:
        r = con.execute("SELECT f.locator, e.image_path, ev.options FROM fs_meta f "
                        "JOIN items i ON i.id=f.item_id JOIN evidence_image e ON e.evidence_id=i.evidence_id "
                        "JOIN evidence ev ON ev.id=i.evidence_id WHERE f.item_id=?", (row["id"],)).fetchone()
    except sqlite3.OperationalError:
        return None
    if r is None or not r[0]:
        return None
    try:
        loc = json.loads(r[0])
        opts = json.loads(r[2] or "{}") or {}
    except (TypeError, ValueError):
        return None
    img = loc.get("image") or r[1]
    return {"locator": loc, "image_path": img, "available": bool(img) and os.path.isfile(img), "options": opts}


def locate(case: Case, row) -> tuple[str, str, int] | None:
    """('cas', sha256, size) | ('file', path, size) | ('image', locator JSON, size) | None."""
    sha = row["sha256"]
    if row["stored"] and sha and case.cas.has(sha):
        return "cas", sha, case.cas.size(sha)
    p = source_path(case.db, row)
    if p:
        return "file", p, os.path.getsize(p)
    im = image_source(case.db, row)
    if im is not None and im["available"] and _get(row, "size") is not None:
        try:
            from analyser.ingest.image_ingest import register_keys
            register_keys(im["image_path"], im["options"])   # encrypted volumes: keys of this evidence
        except Exception:  # noqa: BLE001
            return None
        return "image", json.dumps(im["locator"]), int(row["size"])
    return None


def content_source(case: Case, row) -> dict:
    """Where an item's content comes from, with a label for the UI / reports."""
    if row["is_dir"]:
        return {"source": None, "available": False, "label": "Folders have no content"}
    src = locate(case, row)
    if src is None:
        im = image_source(case.db, row)
        if im is not None:
            return {"source": "image", "available": False, "image_path": im["image_path"],
                    "label": f"Not stored in the case and the disk image is not available ({im['image_path']})"}
        return {"source": None, "available": False, "label": "Native content not available"}
    if src[0] == "cas":
        return {"source": "case_store", "available": True, "size": src[2], "label": "stored in the case"}
    if src[0] == "file":
        return {"source": "source_file", "available": True, "size": src[2], "path": src[1],
                "label": "read from the original evidence folder, not stored in the case"}
    im = image_source(case.db, row) or {}
    return {"source": "image", "available": True, "size": src[2], "image_path": im.get("image_path"),
            "label": IMAGE_LABEL}


def require(case: Case, row) -> tuple[str, str, int]:
    if row["is_dir"]:
        raise HTTPException(404, "Folders have no content")
    src = locate(case, row)
    if src is None:
        if row["stored"]:
            raise HTTPException(404, "Content missing from the case store")
        im = image_source(case.db, row)
        if im is not None:
            raise HTTPException(404, "This item was listed from a disk image and its content was not stored in the "
                                     f"case; the image is not available at {im['image_path']}. Reconnect the image "
                                     "(same path) to read it.")
        raise HTTPException(404, "Native content was not stored in the case (index-only ingest) and the "
                                 "original source is not reachable")
    return src


def _open_image(ref: str):
    from analyser.ingest.image_ingest import open_locator
    return open_locator(json.loads(ref))


def iter_range(case_path: str, src: tuple[str, str, int], start: int, end: int):
    """Generator of bytes [start, end). Opens its own connection (safe after request returns)."""
    kind, ref, _ = src
    if kind == "cas":
        c = Case(case_path, readonly=True)
        try:
            yield from c.cas.iter_chunks(ref, start, end)
        finally:
            c.close()
    elif kind == "image":
        with _open_image(ref) as f:
            f.seek(start)
            left = end - start
            while left > 0:
                b = f.read(min(READ_BLOCK, left))
                if not b:
                    break
                left -= len(b)
                yield b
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
    if kind == "image":
        with _open_image(ref) as f:
            f.seek(start)
            return f.read(max(0, end - start))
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
