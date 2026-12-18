"""iOS location stores -> ``media.gps`` (so the Locations page / map shows them) and Photos asset metadata.

routined (/private/var/mobile/Library/Caches/com.apple.routined/Cache.sqlite, .../Local.sqlite, Cloud-V2.sqlite)
  ZRTCLLOCATIONMO                      raw location fixes: ZTIMESTAMP (Cocoa), ZLATITUDE, ZLONGITUDE, ZALTITUDE,
                                       ZHORIZONTALACCURACY, ZVERTICALACCURACY, ZSPEED, ZCOURSE
  ZRTVISITMO                           visits: ZENTRYDATE, ZEXITDATE, ZLOCATIONLATITUDE/LONGITUDE, ZLOCATIONUNCERTAINTY,
                                       ZCONFIDENCE
  ZRTLEARNEDLOCATIONOFINTERESTVISITMO  significant-location visits: ZENTRYDATE, ZEXITDATE, ZLOCATIONLATITUDE/LONGITUDE,
                                       ZLOCATIONHORIZONTALUNCERTAINTY, ZCONFIDENCE, ZLOCATIONOFINTEREST
  ZRTLEARNEDVISITMO (+ ZRTLEARNEDPLACEMO / ZRTMAPITEMMO / ZRTADDRESSMO)  learned visits with place name / address
Photos.sqlite (/private/var/mobile/Media/PhotoData/Photos.sqlite)
  ZASSET (iOS 14+) / ZGENERICASSET (iOS 11-13): ZFILENAME, ZDIRECTORY, ZDATECREATED, ZMODIFICATIONDATE, ZADDEDDATE,
  ZLATITUDE / ZLONGITUDE (-180 = no location), ZTRASHEDSTATE (1 = in Recently Deleted), ZTRASHEDDATE, ZHIDDEN,
  ZFAVORITE, ZKIND (0 photo, 1 video), ZUUID; ZADDITIONALASSETATTRIBUTES (ZASSET): ZORIGINALFILENAME,
  ZTIMEZONENAME, ZIMPORTEDBYBUNDLEIDENTIFIER, ZEXIFTIMESTAMPSTRING
  Geotagged assets -> ``media.gps``; the rest -> ``photos.metadata`` (one artifact per asset either way).
consolidated.db (iOS 4, legacy): CellLocation / WifiLocation (Timestamp Cocoa, Latitude, Longitude).

Schema reference: iLEAPP routinedVisits.py, appleMapsTrips.py, iOSCacheLocations.py, photosMetadata.py (MIT).
"""
from __future__ import annotations

from .. import sqlite_decoder
from ._common import cocoa, cols, mk, pick, result, text, utc_keys

ROUTINED = ("ZRTCLLOCATIONMO", "ZRTVISITMO", "ZRTLEARNEDLOCATIONOFINTERESTVISITMO", "ZRTLEARNEDVISITMO")


def _ok(lat, lon) -> bool:
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    return -90 <= lat <= 90 and -180 < lon <= 180 and not (lat == 0 and lon == 0)


def _is_routined(tables: set, conn, ctx) -> bool:
    return any(t in tables for t in ROUTINED)


def _gps(ts, raw, lat, lon, kind, label, extra, app, tail, slug):
    data = {"lat": float(lat), "lon": float(lon), "location_kind": kind, "source_label": label, **extra,
            **utc_keys(raw, ts)}
    return mk("media.gps", ts, f"{label}: {float(lat):.5f}, {float(lon):.5f}" + (
        f" · {extra['place_name']}" if extra.get("place_name") else ""), data, app, tail, slug=slug)


@sqlite_decoder("ios.routined", "ios", _is_routined)
def parse_routined(conn, tables: set, limit: int, ctx):
    arts = []
    counts = {}
    if "ZRTCLLOCATIONMO" in tables:
        c = cols(conn, "ZRTCLLOCATIONMO")
        names = ("ZTIMESTAMP", "ZLATITUDE", "ZLONGITUDE", "ZALTITUDE", "ZHORIZONTALACCURACY", "ZVERTICALACCURACY",
                 "ZSPEED", "ZCOURSE")
        n = 0
        for row in conn.execute("SELECT Z_PK, " + ", ".join(pick(c, "", x) for x in names) +
                                f" FROM ZRTCLLOCATIONMO ORDER BY {pick(c, '', 'ZTIMESTAMP')}"):
            if len(arts) >= limit:
                break
            pk = row[0]
            v = dict(zip(names, row[1:]))
            if not _ok(v["ZLATITUDE"], v["ZLONGITUDE"]):
                continue
            ts = cocoa(v["ZTIMESTAMP"])
            spd = v["ZSPEED"]
            arts.append(_gps(ts, v["ZTIMESTAMP"], v["ZLATITUDE"], v["ZLONGITUDE"], "fix", "iOS location fix (routined)",
                             {"alt": v["ZALTITUDE"], "accuracy_m": v["ZHORIZONTALACCURACY"],
                              "vertical_accuracy_m": v["ZVERTICALACCURACY"],
                              "speed_mps": spd if spd is not None and spd >= 0 else None, "course": v["ZCOURSE"],
                              "source_table": "ZRTCLLOCATIONMO"},
                             "routined", f"table=ZRTCLLOCATIONMO;pk={pk}", "routined"))
            n += 1
        counts["fixes"] = n
    for table, kind, label in (("ZRTVISITMO", "visit", "iOS visit (routined)"),
                               ("ZRTLEARNEDLOCATIONOFINTERESTVISITMO", "significant_visit",
                                "iOS significant location visit")):
        if table not in tables:
            continue
        c = cols(conn, table)
        names = ("ZENTRYDATE", "ZEXITDATE", "ZLOCATIONLATITUDE", "ZLOCATIONLONGITUDE", "ZCONFIDENCE")
        unc = pick(c, "", "ZLOCATIONHORIZONTALUNCERTAINTY", "ZLOCATIONUNCERTAINTY")
        n = 0
        for row in conn.execute("SELECT Z_PK, " + ", ".join(pick(c, "", x) for x in names) + f", {unc} FROM {table} "
                                f"ORDER BY {pick(c, '', 'ZENTRYDATE')}"):
            if len(arts) >= limit:
                break
            pk, entry, exit_, lat, lon, conf, u = row
            if not _ok(lat, lon):
                continue
            ts, te = cocoa(entry), cocoa(exit_)
            arts.append(_gps(ts, entry, lat, lon, kind, label,
                             {"entry_ts": ts, "exit_ts": te,
                              "duration_s": round(te - ts) if ts is not None and te is not None and te >= ts else None,
                              "accuracy_m": u, "confidence": conf, "source_table": table},
                             "routined", f"table={table};pk={pk}", "routined"))
            n += 1
        counts[kind] = n
    if "ZRTLEARNEDVISITMO" in tables:
        c = cols(conn, "ZRTLEARNEDVISITMO")
        joins, place_cols = "", "NULL, NULL, NULL, NULL"
        if "ZRTLEARNEDPLACEMO" in tables and "ZPLACE" in c:
            pc = cols(conn, "ZRTLEARNEDPLACEMO")
            joins = " LEFT JOIN ZRTLEARNEDPLACEMO p ON p.Z_PK = v.ZPLACE"
            mi = ac = set()
            if "ZRTMAPITEMMO" in tables and "ZMAPITEM" in pc:
                mi = cols(conn, "ZRTMAPITEMMO")
                joins += " LEFT JOIN ZRTMAPITEMMO m ON m.Z_PK = p.ZMAPITEM"
                if "ZRTADDRESSMO" in tables and "ZMAPITEM" in cols(conn, "ZRTADDRESSMO"):
                    ac = cols(conn, "ZRTADDRESSMO")
                    joins += " LEFT JOIN ZRTADDRESSMO a ON a.ZMAPITEM = m.Z_PK"
            place_cols = (f"{pick(pc, 'p', 'ZCUSTOMLABEL')}, {pick(mi, 'm', 'ZNAME')}, {pick(mi, 'm', 'ZCATEGORY')}, "
                          f"TRIM(COALESCE({pick(ac, 'a', 'ZSUBTHOROUGHFARE')}, '') || ' ' || "
                          f"COALESCE({pick(ac, 'a', 'ZTHOROUGHFARE')}, '') || ', ' || "
                          f"COALESCE({pick(ac, 'a', 'ZLOCALITY')}, '') || ', ' || "
                          f"COALESCE({pick(ac, 'a', 'ZADMINISTRATIVEAREA')}, '') || ' ' || "
                          f"COALESCE({pick(ac, 'a', 'ZPOSTALCODE')}, '') || ', ' || "
                          f"COALESCE({pick(ac, 'a', 'ZCOUNTRY')}, ''), ' ,')")
        q = (f"SELECT v.Z_PK, {pick(c, 'v', 'ZENTRYDATE')}, {pick(c, 'v', 'ZEXITDATE')}, "
             f"{pick(c, 'v', 'ZLOCATIONLATITUDE')}, {pick(c, 'v', 'ZLOCATIONLONGITUDE')}, "
             f"{pick(c, 'v', 'ZLOCATIONUNCERTAINTY')}, {pick(c, 'v', 'ZCONFIDENCE')}, {place_cols} "
             f"FROM ZRTLEARNEDVISITMO v{joins} ORDER BY 2")
        n = 0
        for pk, entry, exit_, lat, lon, u, conf, custom, pname, pcat, addr in conn.execute(q):
            if len(arts) >= limit:
                break
            if not _ok(lat, lon):
                continue
            ts, te = cocoa(entry), cocoa(exit_)
            addr = text(addr)
            if addr and not addr.replace(",", "").strip():
                addr = None
            arts.append(_gps(ts, entry, lat, lon, "learned_visit", "iOS learned visit (routined)",
                             {"entry_ts": ts, "exit_ts": te, "accuracy_m": u, "confidence": conf,
                              "place_name": text(custom) or text(pname), "place_category": text(pcat),
                              "address": addr, "source_table": "ZRTLEARNEDVISITMO"},
                             "routined", f"table=ZRTLEARNEDVISITMO;pk={pk}", "routined"))
            n += 1
        counts["learned_visit"] = n
    return result(arts, [], "Locations (iOS routined)", locations=counts)


# ------------------------------------------------------------------ Photos.sqlite
def _asset_table(tables: set, conn):
    for t in ("ZASSET", "ZGENERICASSET"):
        if t in tables and {"ZFILENAME", "ZDIRECTORY", "ZLATITUDE", "ZLONGITUDE", "ZDATECREATED"} <= cols(conn, t):
            return t
    return None


def _is_photos(tables: set, conn, ctx) -> bool:
    return _asset_table(tables, conn) is not None


@sqlite_decoder("ios.photos", "ios", _is_photos)
def parse_photos(conn, tables: set, limit: int, ctx):
    t = _asset_table(tables, conn)
    c = cols(conn, t)
    names = ("ZFILENAME", "ZDIRECTORY", "ZDATECREATED", "ZMODIFICATIONDATE", "ZADDEDDATE", "ZLATITUDE", "ZLONGITUDE",
             "ZTRASHEDSTATE", "ZTRASHEDDATE", "ZHIDDEN", "ZFAVORITE", "ZKIND", "ZUUID", "ZUNIFORMTYPEIDENTIFIER",
             "ZSAVEDASSETTYPE", "ZWIDTH", "ZHEIGHT")
    sel = ", ".join(pick(c, "x", n) for n in names)
    extra_names = ("ZORIGINALFILENAME", "ZTIMEZONENAME", "ZIMPORTEDBYBUNDLEIDENTIFIER", "ZEXIFTIMESTAMPSTRING",
                   "ZORIGINALFILESIZE")
    join = ""
    if "ZADDITIONALASSETATTRIBUTES" in tables and "ZASSET" in cols(conn, "ZADDITIONALASSETATTRIBUTES"):
        ac = cols(conn, "ZADDITIONALASSETATTRIBUTES")
        sel += ", " + ", ".join(pick(ac, "aa", n) for n in extra_names)
        join = " LEFT JOIN ZADDITIONALASSETATTRIBUTES aa ON aa.ZASSET = x.Z_PK"
    else:
        sel += ", NULL" * len(extra_names)
    arts = []
    geo = trashed = 0
    for row in conn.execute(f"SELECT x.Z_PK, {sel} FROM {t} x{join} ORDER BY x.ZDATECREATED, x.Z_PK"):
        if len(arts) >= limit:
            break
        pk = row[0]
        v = dict(zip(names + extra_names, row[1:]))
        ts = cocoa(v["ZDATECREATED"])
        fn, d = text(v["ZFILENAME"]), text(v["ZDIRECTORY"])
        path = f"{d}/{fn}" if d and fn else fn
        is_trashed = v["ZTRASHEDSTATE"] == 1
        trashed += bool(is_trashed)
        data = {"filename": fn, "original_filename": text(v["ZORIGINALFILENAME"]), "directory": d,
                "media_path": path, "device_path": f"/private/var/mobile/Media/{path}" if path else None,
                "created_ts": ts, "modified_ts": cocoa(v["ZMODIFICATIONDATE"]), "added_ts": cocoa(v["ZADDEDDATE"]),
                "trashed": True if is_trashed else None, "trashed_state_raw": v["ZTRASHEDSTATE"],
                "trashed_ts": cocoa(v["ZTRASHEDDATE"]), "hidden": True if v["ZHIDDEN"] else None,
                "favorite": True if v["ZFAVORITE"] else None,
                "kind": {0: "photo", 1: "video"}.get(v["ZKIND"], v["ZKIND"]), "uti": text(v["ZUNIFORMTYPEIDENTIFIER"]),
                "saved_asset_type_raw": v["ZSAVEDASSETTYPE"], "uuid": text(v["ZUUID"]), "width": v["ZWIDTH"],
                "height": v["ZHEIGHT"], "time_zone_name": text(v["ZTIMEZONENAME"]),
                "imported_by": text(v["ZIMPORTEDBYBUNDLEIDENTIFIER"]), "exif_time": text(v["ZEXIFTIMESTAMPSTRING"]),
                "original_size": v["ZORIGINALFILESIZE"], "source_table": t}
        flags = " ".join(x for x in ("[recently deleted]" if is_trashed else "", "[hidden]" if v["ZHIDDEN"] else "")
                         if x)
        tail = f"table={t};pk={pk}"
        if _ok(v["ZLATITUDE"], v["ZLONGITUDE"]) and float(v["ZLONGITUDE"]) != -180.0:
            geo += 1
            arts.append(_gps(ts, v["ZDATECREATED"], v["ZLATITUDE"], v["ZLONGITUDE"], "photo",
                             f"Photo {fn or ''}{(' ' + flags) if flags else ''}".strip(), data, "Photos", tail, "photos"))
        else:
            data.update(utc_keys(v["ZDATECREATED"], ts))
            arts.append(mk("photos.metadata", ts, f"{fn or '(no name)'}{(' ' + flags) if flags else ''}", data,
                           "Photos", tail, slug="photos"))
    return result(arts, [], "Photos library (iOS Photos.sqlite)", assets=len(arts), geotagged=geo, trashed=trashed)


# ------------------------------------------------------------------ consolidated.db (legacy, iOS 4)
def _is_consolidated(tables: set, conn, ctx) -> bool:
    return ("CellLocation" in tables or "WifiLocation" in tables) and any(
        {"Timestamp", "Latitude", "Longitude"} <= cols(conn, t) for t in ("CellLocation", "WifiLocation") if t in tables)


@sqlite_decoder("ios.consolidated", "ios", _is_consolidated)
def parse_consolidated(conn, tables: set, limit: int, ctx):
    arts = []
    for t, label, key in (("CellLocation", "Cell tower location (consolidated.db)", ("MCC", "MNC", "LAC", "CI")),
                          ("WifiLocation", "Wi-Fi location (consolidated.db)", ("MAC",))):
        if t not in tables:
            continue
        c = cols(conn, t)
        if not {"Timestamp", "Latitude", "Longitude"} <= c:
            continue
        ks = ", ".join(pick(c, "", k) for k in key)
        for row in conn.execute(f"SELECT rowid, Timestamp, Latitude, Longitude, {pick(c, '', 'HorizontalAccuracy')}, "
                                f"{ks} FROM {t} ORDER BY Timestamp"):
            if len(arts) >= limit:
                break
            rid, tsr, lat, lon, acc = row[:5]
            if not _ok(lat, lon):
                continue
            ts = cocoa(tsr)
            arts.append(_gps(ts, tsr, lat, lon, "network_location", label,
                             {"accuracy_m": acc, **{k.lower(): text(x) if isinstance(x, bytes) else x
                                                    for k, x in zip(key, row[5:])}, "source_table": t},
                             "consolidated", f"table={t};rowid={rid}", "consolidated"))
    return result(arts, [], "Locations (iOS consolidated.db, legacy)")
