"""Safari / WebKit / CFNetwork ``Cache.db`` (SQLite; macOS ~/Library/Caches/<bundle id>/Cache.db, iOS app caches).

Tables: cfurl_cache_response (entry_ID, request_key = URL, time_stamp 'YYYY-MM-DD HH:MM:SS' UTC, partition),
cfurl_cache_blob_data (response_object = binary plist of the archived NSHTTPURLResponse with the header dictionary),
cfurl_cache_receiver_data (isDataOnFS, receiver_data = the body, or - when isDataOnFS = 1 - the file name of the body
in the sibling ``fsCachedData`` folder).
"""
from __future__ import annotations

import datetime as _dt
import plistlib
import sqlite3
from typing import Callable, Iterator, Optional

from .model import CachedObject, ok_ts

TABLES = {"cfurl_cache_response", "cfurl_cache_blob_data", "cfurl_cache_receiver_data"}


def is_cachedb(table_names: set) -> bool:
    return TABLES <= {t.lower() for t in table_names}


def _ts(s) -> Optional[float]:
    if not s:
        return None
    try:
        return ok_ts(_dt.datetime.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=_dt.timezone.utc).timestamp())
    except ValueError:
        return None


def _headers_from_plist(blob) -> tuple[Optional[int], list]:
    if not blob:
        return None, []
    try:
        p = plistlib.loads(bytes(blob))
    except Exception:  # noqa: BLE001
        return None, []
    status = None
    found: list = []

    def walk(o, depth=0):
        nonlocal status
        if depth > 8 or found:
            return
        if isinstance(o, dict):
            keys = {str(k).lower() for k in o}
            if keys & {"content-type", "content-length", "date", "last-modified", "server", "cache-control"}:
                found.extend((str(k), str(v)) for k, v in o.items())
                return
            for v in o.values():
                walk(v, depth + 1)
        elif isinstance(o, list):
            for v in o:
                if isinstance(v, int) and 100 <= v <= 599 and status is None:
                    status = v
                walk(v, depth + 1)
    walk(p)
    return status, found


def parse_cachedb(conn: sqlite3.Connection, read_fs_cached: Optional[Callable[[str], Optional[bytes]]] = None,
                  name: str = "Cache.db", limit: int = 500_000) -> Iterator[CachedObject]:
    q = ("SELECT r.entry_ID, r.request_key, r.time_stamp, b.response_object, d.isDataOnFS, d.receiver_data "
         "FROM cfurl_cache_response r LEFT JOIN cfurl_cache_blob_data b ON b.entry_ID = r.entry_ID "
         "LEFT JOIN cfurl_cache_receiver_data d ON d.entry_ID = r.entry_ID ORDER BY r.entry_ID LIMIT ?")
    for eid, url, stamp, resp, on_fs, body in conn.execute(q, (limit,)):
        obj = CachedObject("safari_cachedb", url or "", url)
        obj.times["cached"] = _ts(stamp)
        st, headers = _headers_from_plist(resp)
        obj.headers = headers
        if st:
            obj.status_line = f"HTTP/1.1 {st}"
        obj.body_decoded = True   # CFNetwork stores the decoded body even when Content-Encoding is listed
        obj.provenance = {"file": name, "table": "cfurl_cache_receiver_data", "entry_id": eid}
        if on_fs:
            ref = (body.decode("utf-8", "replace") if isinstance(body, bytes) else str(body or "")).strip("\x00 ")
            obj.body_ref = {"fs_cached_data": ref}
            if read_fs_cached and ref:
                obj.body = read_fs_cached(ref)
            if obj.body is None:
                obj.notes.append(f"body stored in fsCachedData/{ref} (linked when that file is in the case)")
        elif body is not None:
            obj.body = bytes(body) if not isinstance(body, str) else body.encode("utf-8")
        if obj.body is not None:
            obj.body_size = len(obj.body)
        yield obj
