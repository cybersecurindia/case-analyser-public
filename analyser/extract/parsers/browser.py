"""Chromium (Chrome/Edge/Brave/Opera) History and Firefox places.sqlite parsers."""
from __future__ import annotations

import sqlite3

from . import art

WEBKIT_EPOCH = 11644473600


def webkit_ts(v):
    try:
        v = int(v or 0)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    ts = v / 1_000_000 - WEBKIT_EPOCH
    return ts if 0 < ts < 4102444800 else None


def prtime_ts(v):
    try:
        v = int(v or 0)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    ts = v / 1_000_000
    return ts if 0 < ts < 4102444800 else None


def _cols(conn, table):
    try:
        return {r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}
    except sqlite3.Error:
        return set()


def is_chromium(tables: set) -> bool:
    return "urls" in tables and "visits" in tables


def is_firefox(tables: set) -> bool:
    return "moz_places" in tables


def parse_chromium(conn: sqlite3.Connection, tables: set, limit: int = 200_000) -> list[dict]:
    out: list[dict] = []
    browser = "Chromium"
    try:
        if "visits" in tables:
            q = ("SELECT v.id, u.url, u.title, v.visit_time, u.visit_count, v.transition, u.typed_count "
                 "FROM visits v JOIN urls u ON u.id = v.url ORDER BY v.visit_time")
            for vid, url, title, vt, vc, tr, typed in conn.execute(q):
                if len(out) >= limit:
                    break
                ts = webkit_ts(vt)
                out.append(art("web.visit", ts, title or url,
                               {"url": url, "title": title, "visit_time": ts, "visit_count": vc,
                                "typed": bool(typed), "transition": (tr or 0) & 0xFF, "browser": browser},
                               f"table=visits;id={vid}"))
        if not out and "urls" in tables:
            for uid, url, title, lv, vc in conn.execute(
                    "SELECT id, url, title, last_visit_time, visit_count FROM urls"):
                if len(out) >= limit:
                    break
                ts = webkit_ts(lv)
                out.append(art("web.visit", ts, title or url,
                               {"url": url, "title": title, "visit_time": ts, "visit_count": vc,
                                "browser": browser}, f"table=urls;id={uid}"))
    except sqlite3.Error:
        pass
    try:
        if "downloads" in tables:
            cols = _cols(conn, "downloads")
            chains = {}
            if "downloads_url_chains" in tables:
                for did, url in conn.execute(
                        "SELECT id, url FROM downloads_url_chains ORDER BY id, chain_index"):
                    chains[did] = url  # last in chain = final url
            sel = ["id", "target_path" if "target_path" in cols else "full_path" if "full_path" in cols else "''",
                   "start_time", "total_bytes" if "total_bytes" in cols else "0",
                   "tab_url" if "tab_url" in cols else "''", "url" if "url" in cols else "''",
                   "end_time" if "end_time" in cols else "0", "mime_type" if "mime_type" in cols else "''"]
            for did, path, st, tb, tab_url, url, et, mime in conn.execute(f"SELECT {', '.join(sel)} FROM downloads"):
                if len(out) >= limit:
                    break
                url = chains.get(did) or url or tab_url
                ts = webkit_ts(st)
                if ts is None and st and st < 4102444800:
                    ts = float(st)  # very old schema stored unix seconds
                fname = (path or "").replace("\\", "/").rsplit("/", 1)[-1]
                out.append(art("web.download", ts, fname or url or "download",
                               {"target_path": path, "url": url, "total_bytes": tb, "start_time": ts,
                                "end_time": webkit_ts(et), "mime_type": mime, "browser": browser},
                               f"table=downloads;id={did}"))
    except sqlite3.Error:
        pass
    try:
        if "keyword_search_terms" in tables:
            q = ("SELECT k.rowid, k.term, u.url, u.last_visit_time FROM keyword_search_terms k "
                 "LEFT JOIN urls u ON u.id = k.url_id")
            for rid, term, url, lv in conn.execute(q):
                if len(out) >= limit:
                    break
                ts = webkit_ts(lv)
                out.append(art("web.search", ts, term, {"term": term, "url": url, "browser": browser},
                               f"table=keyword_search_terms;rowid={rid}"))
    except sqlite3.Error:
        pass
    return out


def parse_firefox(conn: sqlite3.Connection, tables: set, limit: int = 200_000) -> list[dict]:
    out: list[dict] = []
    browser = "Firefox"
    try:
        if "moz_historyvisits" in tables:
            q = ("SELECT v.id, p.url, p.title, v.visit_date, p.visit_count, v.visit_type "
                 "FROM moz_historyvisits v JOIN moz_places p ON p.id = v.place_id ORDER BY v.visit_date")
            for vid, url, title, vd, vc, vt in conn.execute(q):
                if len(out) >= limit:
                    break
                ts = prtime_ts(vd)
                out.append(art("web.visit", ts, title or url,
                               {"url": url, "title": title, "visit_time": ts, "visit_count": vc,
                                "transition": vt, "browser": browser}, f"table=moz_historyvisits;id={vid}"))
    except sqlite3.Error:
        pass
    try:
        if "moz_bookmarks" in tables:
            folders = {i: t for i, t in conn.execute("SELECT id, title FROM moz_bookmarks WHERE type = 2")}
            q = ("SELECT b.id, b.title, p.url, b.dateAdded, b.parent FROM moz_bookmarks b "
                 "JOIN moz_places p ON p.id = b.fk WHERE b.type = 1")
            for bid, title, url, da, par in conn.execute(q):
                if len(out) >= limit:
                    break
                ts = prtime_ts(da)
                out.append(art("web.bookmark", ts, title or url,
                               {"url": url, "title": title, "added": ts, "folder": folders.get(par),
                                "browser": browser}, f"table=moz_bookmarks;id={bid}"))
    except sqlite3.Error:
        pass
    try:
        if "moz_annos" in tables and "moz_anno_attributes" in tables:
            q = ("SELECT a.id, a.content, p.url, a.dateAdded FROM moz_annos a "
                 "JOIN moz_anno_attributes n ON n.id = a.anno_attribute_id "
                 "JOIN moz_places p ON p.id = a.place_id WHERE n.name = 'downloads/destinationFileURI'")
            for aid, dest, url, da in conn.execute(q):
                if len(out) >= limit:
                    break
                ts = prtime_ts(da)
                path = (dest or "").replace("file:///", "")
                out.append(art("web.download", ts, path.rsplit("/", 1)[-1] or url,
                               {"target_path": path, "url": url, "start_time": ts, "total_bytes": None,
                                "browser": browser}, f"table=moz_annos;id={aid}"))
    except sqlite3.Error:
        pass
    return out
