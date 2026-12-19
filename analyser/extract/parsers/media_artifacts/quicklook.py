"""macOS Quick Look thumbnail cache (``.../C/com.apple.QuickLook.thumbnailcache/index.sqlite`` + ``thumbnails.data``;
macOS 10.8 .. 10.14 layout).

index.sqlite
  files       file_id / rowid, folder, file_name, version (binary plist: 'date' = last modification of the source
              file as Quick Look saw it, 'size' = its size, 'gen')
  thumbnails  file_id, size (requested size), width, height, bitspercomponent, bitsperpixel, bytesperrow,
              bitmapdata_location, bitmapdata_length (offset / length in thumbnails.data), hit_count,
              last_hit_date (Mac absolute time: seconds since 2001-01-01 UTC)
thumbnails.data
  raw bitmaps (32-bit RGBA rows of ``bytesperrow`` bytes). Rendered to PNG by ``render``.

The source path and size come from the index even when the source file no longer exists.
"""
from __future__ import annotations

import io
import plistlib
import sqlite3
from typing import Optional

from ..os_common import iso, mac_abs

MAX_ROWS = 200_000


def is_index(tables: set, path: str = "") -> bool:
    t = {x.lower() for x in tables}
    return {"files", "thumbnails"} <= t and ("quicklook" in path.lower() or not path)


def _version(blob) -> dict:
    if not blob:
        return {}
    try:
        p = plistlib.loads(bytes(blob))
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    if isinstance(p, dict):
        d = p.get("date")
        if d is not None:
            try:
                out["source_modified_ts"] = d.timestamp() if hasattr(d, "timestamp") else mac_abs(d)
            except Exception:  # noqa: BLE001
                pass
        if isinstance(p.get("size"), int):
            out["source_size"] = p["size"]
    return out


def _cols(conn, t: str) -> set:
    return {r[1].lower() for r in conn.execute(f'PRAGMA table_info("{t}")')}


def read_index(conn: sqlite3.Connection, limit: int = MAX_ROWS) -> list[dict]:
    fc = _cols(conn, "files")
    tc = _cols(conn, "thumbnails")
    fid = "file_id" if "file_id" in fc else "rowid"
    want = [c for c in ("size", "width", "height", "bitspercomponent", "bitsperpixel", "bytesperrow",
                        "bitmapdata_location", "bitmapdata_length", "hit_count", "last_hit_date") if c in tc]
    sel = ", ".join(f"t.{c}" for c in want)
    q = (f"SELECT t.rowid, f.{fid}, f.folder, f.file_name, f.version{', ' + sel if sel else ''} FROM thumbnails t "
         f"LEFT JOIN files f ON f.{fid} = t.file_id ORDER BY t.rowid LIMIT ?")
    out = []
    for r in conn.execute(q, (limit,)):
        d = {"thumbnail_rowid": r[0], "file_id": r[1], "folder": r[2], "file_name": r[3]}
        d.update(dict(zip(want, r[5:])))
        d.update(_version(r[4]))
        folder = (d.get("folder") or "").rstrip("/")
        d["source_path"] = f"{folder}/{d['file_name']}" if d.get("file_name") else None
        d["last_hit_ts"] = mac_abs(d.get("last_hit_date"))
        d["last_hit"] = iso(d["last_hit_ts"])
        d["source_modified"] = iso(d.get("source_modified_ts"))
        out.append(d)
    return out


def render(row: dict, data: bytes) -> Optional[bytes]:
    """PNG of one thumbnail bitmap from thumbnails.data (None when the bitmap is out of range / malformed)."""
    from PIL import Image
    try:
        off, ln = int(row.get("bitmapdata_location") or 0), int(row.get("bitmapdata_length") or 0)
        w, h = int(row.get("width") or 0), int(row.get("height") or 0)
        bpr = int(row.get("bytesperrow") or w * 4)
    except (TypeError, ValueError):
        return None
    if not (0 < w <= 4096 and 0 < h <= 4096) or ln <= 0 or off < 0 or off + ln > len(data) or bpr < w * 4 \
            or bpr * h > ln:
        return None
    raw = data[off:off + bpr * h]
    im = Image.frombuffer("RGBA", (w, h), raw, "raw", "RGBA", bpr, 1)
    out = io.BytesIO()
    im.save(out, "PNG", optimize=False)
    return out.getvalue()
