"""Locations (docs/FEATURES_B1.md §7): every GPS fix recorded in the evidence, with the nearest populated place
from a bundled offline gazetteer (analyser/data/places.csv, Natural Earth, public domain).

Sources
  * ``exif``  - ``media.gps`` artifacts from a picture's EXIF GPS IFD        (locator ``exif:gps``)
  * ``video`` - ``media.gps`` artifacts from a QuickTime/MP4 ISO 6709 atom    (locator ``moov:udta``)
  * ``chat``  - map links shared in chat messages (Google / Apple / OpenStreetMap links, ``geo:`` URIs);
                coordinates parsed from the ``chat.message`` text, with the exact character span (``text_span``)
  * ``takeout`` - Google Takeout Location History / Timeline (analyser/extract/parsers/takeout): ``location.visit``
                (place name, address, duration), ``location.trip`` (start; end in ``end_lat``/``end_lon``) and
                ``location.point`` (raw fixes, thinned at ingest), plus Photos sidecar geoData (``media.gps`` with a
                ``takeout:`` locator)
  * ``other`` - ``media.gps`` artifacts with any other locator

The evidence coordinates are reported exactly as recorded. ``place`` is DERIVED (nearest gazetteer entry by
great-circle distance, mean Earth radius 6371.0088 km) and always carries ``distance_km`` so the examiner can see
how far the fix is from the named place; the gazetteer is coarse (~7,300 towns and cities worldwide).

  GET /api/cases/{c}/locations?custodian=&date_from=&date_to=&source=&item_id=&page=&page_size=&dir=asc|desc
      -> {total, sources: {exif, video, chat, takeout, mobile, other}, page, page_size, items: Location[]}
  GET /api/cases/{c}/locations.csv?<same filters>   (all rows; audit ``locations.export``)

  Location = {artifact_id, item_id, item_name, vpath, ts, time_basis, lat, lon, alt?, source, basis, locator,
              text_span?, sender?, chat?, device?, custodian, is_duplicate,
              place: {name, admin, country, country_code, distance_km, ne_id} | null, maps_url}
  ``time_basis`` states whether ``ts`` is a true UTC time (EXIF times without OffsetTimeOriginal are the camera's
  local clock; the extractor stores them as if UTC).
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
import threading
from datetime import datetime, timezone
from functools import lru_cache
from importlib import resources

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from analyser.api.state import actor_of, state_of
from analyser.api.util import iso, qmarks, time_param

router = APIRouter()

EARTH_RADIUS_KM = 6371.0088          # IUGG mean Earth radius
MAX_PAGE_SIZE = 10000
SOURCES = ("exif", "video", "chat", "takeout", "mobile", "other")
TAKEOUT_TYPES = ("location.visit", "location.trip", "location.point")


# ======================================================================= gazetteer
class Gazetteer:
    """Nearest-place lookup over a 1-degree lat/lon grid. Exact: after a first candidate is found, every grid
    cell that could hold a closer place (by a provable great-circle bound) is checked."""

    CELL = 1.0

    def __init__(self, rows: list[tuple]):
        # rows: (ne_id, name, admin1, country_code, country, lat, lon, population)
        self.rows = rows
        self.grid: dict[tuple[int, int], list[int]] = {}
        for i, r in enumerate(rows):
            self.grid.setdefault(self._cell(r[5], r[6]), []).append(i)

    @staticmethod
    def _cell(lat: float, lon: float) -> tuple[int, int]:
        la = min(89, max(-90, math.floor(lat)))
        lo = math.floor(lon)
        lo = (lo + 180) % 360 - 180
        return la, lo

    def _cands(self, cells) -> list[int]:
        out = []
        for c in cells:
            out.extend(self.grid.get(c, ()))
        return out

    def _best(self, lat: float, lon: float, idx: list[int]):
        best = None
        for i in idx:
            r = self.rows[i]
            d = haversine_km(lat, lon, r[5], r[6])
            # deterministic tie-break: distance, larger population, lower ne_id
            key = (d, -r[7], r[0])
            if best is None or key < best[0]:
                best = (key, i)
        return best

    def nearest(self, lat: float, lon: float) -> tuple[int, float] | None:
        if not self.rows:
            return None
        la0, lo0 = self._cell(lat, lon)
        best = None
        for ring in range(0, 181):
            cells = set()
            for dla in range(-ring, ring + 1):
                la = la0 + dla
                if la < -90 or la > 89:
                    continue
                if abs(dla) == ring:
                    dlos = range(-ring, ring + 1)
                else:
                    dlos = (-ring, ring)
                for dlo in dlos:
                    cells.add((la, (lo0 + dlo + 180) % 360 - 180))
            best = self._best(lat, lon, self._cands(cells))
            if best is not None:
                break
        if best is None:
            return None
        d0 = best[0][0]
        # every place within d0 lies inside this lat/lon window:
        #   |dlat| <= d0/R ;  sin(d/2R) >= cos(phi_max) * sin(|dlon|/2)
        eps = 1e-9
        dphi = d0 / EARTH_RADIUS_KM + eps
        phi = math.radians(lat)
        phimax = min(math.pi / 2, abs(phi) + dphi)
        s = math.sin(min(math.pi / 2, d0 / (2 * EARTH_RADIUS_KM))) + eps
        c = math.cos(phimax)
        full_lon = c <= s or c <= 1e-12
        dlam = math.pi if full_lon else 2 * math.asin(min(1.0, s / c))
        lat_lo, lat_hi = math.degrees(phi - dphi) - 0.01, math.degrees(phi + dphi) + 0.01
        cells = set()
        la_range = range(max(-90, math.floor(lat_lo)), min(89, math.floor(lat_hi)) + 1)
        if full_lon or dlam >= math.pi:
            lo_range = range(-180, 180)
        else:
            lo_range = range(math.floor(lon - math.degrees(dlam) - 0.01), math.floor(lon + math.degrees(dlam) + 0.01) + 1)
        for la in la_range:
            for lo in lo_range:
                cells.add((la, (lo + 180) % 360 - 180))
        best2 = self._best(lat, lon, self._cands(cells))
        if best2 is not None and best2[0] < best[0]:
            best = best2
        return best[1], best[0][0]


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


_gaz: Gazetteer | None = None
_gaz_lock = threading.Lock()


def load_places() -> list[tuple]:
    """Read the bundled gazetteer (works from source and from frozen builds via importlib.resources)."""
    ref = resources.files("analyser.data").joinpath("places.csv")
    rows = []
    with ref.open("r", encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            try:
                rows.append((int(r["ne_id"]), r["name"], r["admin1"], r["country_code"], r["country"],
                             float(r["lat"]), float(r["lon"]), int(r["population"] or 0)))
            except (KeyError, ValueError):
                continue
    return rows


def gazetteer() -> Gazetteer:
    global _gaz
    if _gaz is None:
        with _gaz_lock:
            if _gaz is None:
                _gaz = Gazetteer(load_places())
    return _gaz


@lru_cache(maxsize=200_000)
def nearest_place(lat: float, lon: float) -> dict | None:
    """Nearest gazetteer place to (lat, lon) with its distance; None if the gazetteer is unavailable."""
    try:
        g = gazetteer()
    except (OSError, ModuleNotFoundError, FileNotFoundError):
        return None
    hit = g.nearest(lat, lon)
    if hit is None:
        return None
    r = g.rows[hit[0]]
    return {"name": r[1], "admin": r[2] or None, "country": r[4] or None, "country_code": r[3] or None,
            "distance_km": round(hit[1], 1), "ne_id": r[0]}


def maps_url(lat: float, lon: float) -> str:
    la, lo = _fmt(lat), _fmt(lon)
    return f"https://www.openstreetmap.org/?mlat={la}&mlon={lo}#map=15/{la}/{lo}"


def _fmt(x: float) -> str:
    s = f"{x:.7f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


# ================================================================ chat map links
_LAT = r"([+-]?\d{1,2}\.\d+)"
_LON = r"([+-]?\d{1,3}\.\d+)"
_SEP = r"\s*(?:,|%2C|%2c)\s*"
_CHAT_PATTERNS = [
    # Google Maps: ?q= / ?query= / ?ll= / ?center= / ?daddr= (WhatsApp "location: https://maps.google.com/?q=..")
    re.compile(r"https?://(?:www\.|maps\.)?google\.[a-z.]{2,6}/(?:maps)?[^\s]*?[?&](?:q|query|ll|center|daddr|destination)="
               r"(?:loc:)?" + _LAT + _SEP + _LON, re.I),
    # Google Maps: /@lat,lon,zoom
    re.compile(r"https?://(?:www\.)?google\.[a-z.]{2,6}/maps/[^\s]*?@" + _LAT + r"," + _LON, re.I),
    # Apple Maps
    re.compile(r"https?://maps\.apple\.com/[^\s]*?[?&](?:ll|q|sll|coordinate)=" + _LAT + _SEP + _LON, re.I),
    # OpenStreetMap
    re.compile(r"https?://(?:www\.)?openstreetmap\.org/[^\s]*?[?&]mlat=" + _LAT + r"&mlon=" + _LON, re.I),
    # geo: URI (RFC 5870)
    re.compile(r"\bgeo:" + _LAT + r"," + _LON, re.I),
]
_CHAT_PREFILTER = ("maps", "geo:", "mlat=")


def chat_locations(text: str) -> list[tuple[float, float, int, int]]:
    """Coordinates in map links / geo: URIs inside a chat message: [(lat, lon, start, end)] (distinct, in text
    order). Only links with explicit decimal coordinates are used; place-name searches are ignored."""
    if not text:
        return []
    found = []
    for rx in _CHAT_PATTERNS:
        for m in rx.finditer(text):
            try:
                lat, lon = float(m.group(1)), float(m.group(2))
            except ValueError:
                continue
            if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
                continue
            found.append((lat, lon, m.start(), m.end()))
    found.sort(key=lambda x: x[2])
    out, spans = [], []
    for lat, lon, s, e in found:
        if any(s < pe and ps < e for ps, pe in spans):   # same link matched by two patterns
            continue
        spans.append((s, e))
        out.append((lat, lon, s, e))
    return out


# ======================================================================= queries
def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _time_basis(source: str, meta: dict, data: dict) -> str:
    """How the reported time was recorded (stored times are epoch seconds; local clock values are stored as if UTC
    by the extractors, so this tells the examiner whether 'Z' is a real UTC time)."""
    if source == "exif":
        ex = (meta or {}).get("exif") or {}
        if ex.get("DateTimeOriginal") and ex.get("OffsetTimeOriginal"):
            return f"EXIF DateTimeOriginal with UTC offset {ex['OffsetTimeOriginal']} (converted to UTC)"
        return "EXIF date/time: camera clock, no time zone recorded (shown as recorded, labelled UTC)"
    if source == "video":
        return "QuickTime/MP4 creation time (UTC by specification; some devices write local time)"
    if source == "chat":
        tz = (meta or {}).get("timezone")
        if tz:
            return f"chat message time: {tz}"
        if (data or {}).get("app") == "Telegram":
            return "chat message time (Telegram export unixtime, UTC)"
        return "chat message time as recorded by the source"
    return "time recorded with the GPS artifact"


def _source_of(locator: str | None, category: str | None) -> tuple[str, str]:
    loc = (locator or "").lower()
    if loc.startswith("takeout:"):
        return "takeout", "Google Photos sidecar geoData (Google Takeout; the photo has no EXIF GPS)"
    if loc.startswith("exif"):
        return "exif", "EXIF GPS (picture metadata)"
    if loc.startswith("moov") or (category or "") == "Video":
        return "video", "QuickTime/MP4 location atom (ISO 6709)"
    if loc.startswith("mobile:"):
        return "mobile", f"decoded from a mobile app / system database ({locator})"
    return "other", f"GPS artifact ({locator or 'no locator'})"


def collect(con, custodian: list[str] | None = None, date_from: float | None = None, date_to: float | None = None,
            sources: list[str] | None = None, item_id: int | None = None,
            evidence_id: int | None = None) -> list[dict]:
    """All location records matching the filters (no place lookup), sorted by time (unknown time last)."""
    w, p = [], []
    if custodian:
        w.append(f"i.custodian_id IN (SELECT id FROM custodians WHERE name IN ({qmarks(len(custodian))}))")
        p += custodian
    if date_from is not None:
        w.append("a.ts >= ?")
        p.append(date_from)
    if date_to is not None:
        w.append("a.ts <= ?")
        p.append(date_to)
    if item_id is not None:
        w.append("a.item_id = ?")
        p.append(item_id)
    if evidence_id is not None:
        w.append("i.evidence_id = ?")
        p.append(evidence_id)
    extra = "".join(" AND " + x for x in w)
    cust = {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}
    want = set(sources or SOURCES)
    out: list[dict] = []
    cols = ("a.id, a.item_id, a.ts, a.data, a.locator, i.name, i.vpath, i.custodian_id, i.is_duplicate, i.category, "
            "i.meta, i.evidence_id")
    if want & {"exif", "video", "other", "takeout", "mobile"}:
        for aid, iid, ts, data, loc, name, vpath, cid, dup, cat, meta, ev in con.execute(
                f"SELECT {cols} FROM artifacts a JOIN items i ON i.id = a.item_id "
                f"WHERE a.type = 'media.gps'{extra}", p):
            try:
                d = json.loads(data) or {}
            except (ValueError, TypeError):
                continue
            lat, lon = _num(d.get("lat")), _num(d.get("lon"))
            if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            src, basis = _source_of(loc, cat)
            if src not in want:
                continue
            rec = {"artifact_id": aid, "item_id": iid, "item_name": name, "vpath": vpath, "_ts": ts, "lat": lat,
                   "lon": lon, "source": src, "basis": basis, "locator": loc, "custodian": cust.get(cid),
                   "is_duplicate": bool(dup), "evidence_id": ev,
                   "time_basis": "Google Photos photoTakenTime (UTC)" if src == "takeout"
                   else _time_basis(src, _meta(meta), d)}
            alt = _num(d.get("alt"))
            if alt is not None:
                rec["alt"] = alt
            dev = " ".join(str(x) for x in (d.get("make"), d.get("model")) if x)
            if dev:
                rec["device"] = dev
            out.append(rec)
    if "chat" in want:
        like = " OR ".join("a.data LIKE ?" for _ in _CHAT_PREFILTER)
        for aid, iid, ts, data, loc, name, vpath, cid, dup, cat, meta, ev in con.execute(
                f"SELECT {cols} FROM artifacts a JOIN items i ON i.id = a.item_id "
                f"WHERE a.type = 'chat.message' AND ({like}){extra}",
                [f"%{x}%" for x in _CHAT_PREFILTER] + p):
            try:
                d = json.loads(data) or {}
            except (ValueError, TypeError):
                continue
            text = d.get("text")
            if not isinstance(text, str):
                continue
            found = chat_locations(text)
            tb = _time_basis("chat", _meta(meta), d) if found else ""
            for lat, lon, s, e in found:
                out.append({"artifact_id": aid, "item_id": iid, "item_name": name, "vpath": vpath, "_ts": ts,
                            "lat": lat, "lon": lon, "source": "chat",
                            "basis": "map link in chat message text (coordinates parsed from the link)",
                            "locator": loc, "text_span": [s, e], "sender": d.get("sender"), "chat": d.get("chat"),
                            "custodian": cust.get(cid), "is_duplicate": bool(dup), "time_basis": tb,
                            "evidence_id": ev})
    if "takeout" in want:
        out += _takeout_records(con, cols, extra, p, cust)
    out.sort(key=lambda r: (r["_ts"] is None, r["_ts"] or 0.0, r["artifact_id"], (r.get("text_span") or [0])[0]))
    return out


_TK_BASIS = {
    "location.visit": "Google Takeout Location History: place visit (start of the stay)",
    "location.trip": "Google Takeout Location History: trip / activity segment (start point; end in end_lat/end_lon)",
    "location.point": "Google Takeout Location History: raw location fix (thinned at ingest, see the item's meta)",
}


def _takeout_records(con, cols: str, extra: str, p: list, cust: dict) -> list[dict]:
    out = []
    for aid, iid, ts, data, loc, name, vpath, cid, dup, cat, meta, ev, typ in con.execute(
            f"SELECT {cols}, a.type FROM artifacts a JOIN items i ON i.id = a.item_id "
            f"WHERE a.type IN ({qmarks(len(TAKEOUT_TYPES))}) AND a.locator LIKE 'takeout:%'{extra}",
            [*TAKEOUT_TYPES, *p]):
        try:
            d = json.loads(data) or {}
        except (ValueError, TypeError):
            continue
        lat, lon = _num(d.get("lat")), _num(d.get("lon"))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        kind = typ.split(".", 1)[1]
        rec = {"artifact_id": aid, "item_id": iid, "item_name": name, "vpath": vpath, "_ts": ts, "lat": lat,
               "lon": lon, "source": "takeout", "basis": _TK_BASIS[typ], "locator": loc,
               "custodian": cust.get(cid), "is_duplicate": bool(dup), "evidence_id": ev, "kind": kind,
               "time_basis": "Google Takeout time (UTC; timeline offsets converted)"}
        alt = _num(d.get("altitude_m"))
        if alt is not None:
            rec["alt"] = alt
        if kind == "visit":
            for k in ("name", "address", "semantic_type", "place_id", "duration_min", "start", "end"):
                if d.get(k) not in (None, ""):
                    rec["place_name" if k == "name" else k] = d[k]
        elif kind == "trip":
            el, eo = _num(d.get("end_lat")), _num(d.get("end_lon"))
            if el is not None and eo is not None:
                rec["end_lat"], rec["end_lon"] = el, eo
            for k in ("mode", "distance_m", "start", "end"):
                if d.get(k) not in (None, ""):
                    rec[k] = d[k]
        else:
            if d.get("accuracy_m") is not None:
                rec["accuracy_m"] = d["accuracy_m"]
            if d.get("activity"):
                rec["mode"] = d["activity"]
        out.append(rec)
    return out


def _meta(v) -> dict:
    try:
        m = json.loads(v) if v else {}
    except (ValueError, TypeError):
        return {}
    return m if isinstance(m, dict) else {}


def finish(rec: dict) -> dict:
    """Public shape of a record: ISO time, nearest place and map link."""
    r = {k: v for k, v in rec.items() if k != "_ts"}
    r["ts"] = iso(rec["_ts"])
    r["place"] = nearest_place(rec["lat"], rec["lon"])
    r["maps_url"] = maps_url(rec["lat"], rec["lon"])
    if rec.get("end_lat") is not None and rec.get("end_lon") is not None:
        r["end_place"] = nearest_place(rec["end_lat"], rec["end_lon"])
    return r


def _filters(custodian, date_from, date_to, source):
    cust = [x.strip() for x in (custodian or "").split(",") if x.strip()]
    srcs = [x.strip().lower() for x in (source or "").split(",") if x.strip()]
    bad = [x for x in srcs if x not in SOURCES]
    if bad:
        raise HTTPException(400, f"Invalid source {bad[0]!r}; expected one of {', '.join(SOURCES)}")
    return cust, time_param(date_from, "date_from"), time_param(date_to, "date_to", True), srcs


@router.get("/cases/{c}/locations")
def locations(c: str, request: Request, custodian: str | None = None, date_from: str | None = None,
              date_to: str | None = None, source: str | None = None, item_id: int | None = None, page: int = 1,
              page_size: int = 500, dir: str = "asc", evidence_id: int | None = None):
    cust, df, dt, srcs = _filters(custodian, date_from, date_to, source)
    page = max(1, page or 1)
    page_size = min(MAX_PAGE_SIZE, max(1, page_size or 500))
    with state_of(request).ro(c) as case:
        recs = collect(case.db, cust, df, dt, None, item_id, evidence_id)
    counts = {s: 0 for s in SOURCES}
    for r in recs:
        counts[r["source"]] += 1
    if srcs:
        recs = [r for r in recs if r["source"] in srcs]
    if dir.lower() == "desc":
        recs.reverse()
    sl = recs[(page - 1) * page_size: page * page_size]
    return {"total": len(recs), "sources": counts, "page": page, "page_size": page_size,
            "items": [finish(r) for r in sl]}


CSV_COLUMNS = ["artifact_id", "item_id", "item_name", "vpath", "custodian", "timestamp_utc", "time_basis",
               "latitude", "longitude",
               "altitude_m", "source", "basis", "locator", "text_span", "device", "is_duplicate", "nearest_place",
               "admin1", "country", "country_code", "distance_km", "gazetteer_ne_id", "maps_url",
               "evidence_id", "kind", "recorded_place_name", "recorded_address", "duration_min", "end_latitude",
               "end_longitude", "end_nearest_place", "mode", "distance_m"]


def to_csv(rows: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(CSV_COLUMNS)
    for r in rows:
        pl = r.get("place") or {}
        span = r.get("text_span")
        w.writerow([r["artifact_id"], r["item_id"], r["item_name"], r["vpath"], r.get("custodian") or "",
                    r.get("ts") or "", r.get("time_basis") or "", repr(r["lat"]), repr(r["lon"]), "" if r.get("alt") is None else r["alt"],
                    r["source"], r["basis"], r.get("locator") or "", f"{span[0]}-{span[1]}" if span else "",
                    r.get("device") or "", "yes" if r.get("is_duplicate") else "no", pl.get("name") or "",
                    pl.get("admin") or "", pl.get("country") or "", pl.get("country_code") or "",
                    "" if pl.get("distance_km") is None else pl["distance_km"], pl.get("ne_id") or "",
                    r["maps_url"], r.get("evidence_id") or "", r.get("kind") or "", r.get("place_name") or "",
                    r.get("address") or "", "" if r.get("duration_min") is None else r["duration_min"],
                    "" if r.get("end_lat") is None else repr(r["end_lat"]),
                    "" if r.get("end_lon") is None else repr(r["end_lon"]),
                    (r.get("end_place") or {}).get("name") or "", r.get("mode") or "",
                    "" if r.get("distance_m") is None else r["distance_m"]])
    return "\ufeff" + buf.getvalue()


@router.get("/cases/{c}/locations.csv")
def locations_csv(c: str, request: Request, custodian: str | None = None, date_from: str | None = None,
                  date_to: str | None = None, source: str | None = None, item_id: int | None = None,
                  dir: str = "asc", evidence_id: int | None = None):
    cust, df, dt, srcs = _filters(custodian, date_from, date_to, source)
    st = state_of(request)
    with st.ro(c) as case:
        recs = collect(case.db, cust, df, dt, srcs or None, item_id, evidence_id)
        path = case.path
    if dir.lower() == "desc":
        recs.reverse()
    body = to_csv([finish(r) for r in recs]).encode("utf-8")
    sha = hashlib.sha256(body).hexdigest()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    st.audit(path, "locations.export", actor_of(request), None,
             {"rows": len(recs), "sha256": sha, "filters": {"custodian": cust, "date_from": date_from,
                                                            "date_to": date_to, "source": srcs, "item_id": item_id,
                                                            "evidence_id": evidence_id}})
    return Response(body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="locations-{c}-{stamp}.csv"',
                             "X-Content-SHA256": sha})
