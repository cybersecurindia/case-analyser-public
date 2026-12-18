"""Safari history for iOS: History.db (/private/var/mobile/Library/Safari/History.db; also the Safari app
container's Library/Safari/History.db on iOS 16+).

history_items       id, url, domain_expansion, visit_count, daily_visit_counts
history_visits      id, history_item -> history_items.id, visit_time (Cocoa s), title, load_successful,
                    http_non_get, origin (0 this device, 1 synced from another device via iCloud),
                    redirect_source, redirect_destination
history_tombstones  start_time, end_time, url - history the user CLEARED (record of a deletion, not of a visit)
-> ``web.visit`` (tombstones as ``web.visit`` with ``history_cleared: true`` and no visit time claim).

Schema reference: iLEAPP safariHistory.py (MIT). macOS Safari uses the same schema; it is decoded here too
(``platform`` stays ``ios`` because the schema is shared - check the item's path for the device).
"""
from __future__ import annotations

from .. import sqlite_decoder
from ._common import cocoa, cols, mk, pick, result, text, utc_keys


def _match(tables: set, conn, ctx) -> bool:
    return {"history_items", "history_visits"} <= tables and "visit_time" in cols(conn, "history_visits")


@sqlite_decoder("ios.safari", "ios", _match)
def parse(conn, tables: set, limit: int, ctx):
    ic, vc = cols(conn, "history_items"), cols(conn, "history_visits")
    q = (f"SELECT v.id, v.visit_time, i.url, {pick(vc, 'v', 'title')}, {pick(ic, 'i', 'visit_count')}, "
         f"{pick(ic, 'i', 'domain_expansion')}, {pick(vc, 'v', 'load_successful')}, {pick(vc, 'v', 'origin')}, "
         f"{pick(vc, 'v', 'redirect_source')}, {pick(vc, 'v', 'redirect_destination')}, {pick(vc, 'v', 'http_non_get')}, "
         "i.id FROM history_visits v LEFT JOIN history_items i ON i.id = v.history_item ORDER BY v.visit_time, v.id")
    arts = []
    synced = 0
    for vid, vt, url, title, cnt, dom, ok, origin, rsrc, rdst, nonget, iid in conn.execute(q):
        if len(arts) >= limit:
            break
        ts = cocoa(vt)
        synced += origin == 1
        data = {"url": text(url), "title": text(title), "visit_count": cnt, "domain": text(dom),
                "load_successful": None if ok is None else bool(ok),
                "visit_origin": {0: "this device", 1: "synced (iCloud)"}.get(origin, origin),
                "redirect_source": rsrc, "redirect_destination": rdst, "http_non_get": nonget,
                "browser": "Safari", "history_item_id": iid, "ts": ts, **utc_keys(vt, ts)}
        arts.append(mk("web.visit", ts, text(title) or text(url) or "(no url)", data, "Safari",
                       f"table=history_visits;id={vid}", slug="safari"))
    cleared = 0
    if "history_tombstones" in tables:
        tc = cols(conn, "history_tombstones")
        for row in conn.execute(f"SELECT {pick(tc, '', 'id')}, {pick(tc, '', 'start_time')}, "
                                f"{pick(tc, '', 'end_time')}, {pick(tc, '', 'url')} FROM history_tombstones"):
            if len(arts) >= limit:
                break
            tid, st, en, url = row
            cleared += 1
            data = {"url": text(url), "history_cleared": True, "cleared_range_start_ts": cocoa(st),
                    "cleared_range_end_ts": cocoa(en), "browser": "Safari",
                    "note": "Safari history tombstone: the user cleared history for this URL / time range"}
            arts.append(mk("web.visit", None, f"[history cleared] {text(url) or 'time range'}", data, "Safari",
                           f"table=history_tombstones;id={tid}", slug="safari"))
    return result(arts, [], "Safari history (iOS)", visits=len(arts) - cleared, synced_visits=synced,
                  tombstones=cleared)
