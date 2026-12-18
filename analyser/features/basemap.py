"""Offline basemap for the Locations map (web/src/features/map).

Police laptops are often offline, so the map draws a bundled vector basemap instead of fetching tiles. The data is
Natural Earth (public domain), converted by analyser/data/basemap/_build_basemap.py into plain GeoJSON layers
(WGS 84 lon/lat): South Asia at 1:10m detail (India's states and union territories, roads, railways), the rest of
the world coarser. Country outlines use Natural Earth's India point-of-view edition. Provenance, SHA-256 of every
source file and the licence are in analyser/data/basemap/BASEMAP_LICENSE.txt.

Online street tiles (OpenStreetMap) are never fetched by the server. The browser may fetch them ONLY after the
examiner switches them on in the map (default off). Tile requests reveal the viewed area to the tile server, so
enabling them is audited (``map.online_tiles.enabled``) and an administrator can forbid them with the environment
variable ``CA_MAP_ONLINE_TILES=0`` (the manifest then reports ``online_tiles.allowed = false``).

  GET  /api/basemap                       -> manifest {version, layers: [{id, title, kind, features, bytes, sha256,
                                             url}], attribution, licence_url, detail_bbox, online_tiles}
  GET  /api/basemap/layers/{id}.json      -> the layer's GeoJSON FeatureCollection (ETag = sha256; gzip by the app)
  GET  /api/basemap/licence               -> BASEMAP_LICENSE.txt (text/plain)
  GET  /api/cases/{c}/map/points?custodian=&date_from=&date_to=&source=&evidence_id=
                                        -> {total, sources, kinds, custodians, columns, rows}: compact location records
  POST /api/map/events                  {case, action: online_tiles.enabled | online_tiles.disabled, detail?}
                                        -> audit record ``map.<action>``
  POST /api/map/png?case=&name=&detail= (body: the PNG) -> {url, sha256, bytes}; audit ``map.export.png``
  GET  /api/map/png/{token}             -> the PNG (kept in memory, last 8 exports) for the desktop save dialog
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
from collections import OrderedDict
from importlib import resources

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from analyser.api.state import actor_of, state_of

router = APIRouter()

VERSION = "ne-5.2.0-pre-ca96624-1"
DETAIL_BBOX = [60.0, 5.0, 98.5, 38.0]        # lon_min, lat_min, lon_max, lat_max (the 1:10m detail area)
LAYERS = [
    # id, title, kind (polygon | line | point)
    ("countries", "Countries (India point of view)", "polygon"),
    ("admin1", "States / provinces (South Asia)", "polygon"),
    ("water", "Lakes and rivers", "polygon"),
    ("roads", "Roads", "line"),
    ("railways", "Railways", "line"),
    ("airports", "Airports", "point"),
    ("ports", "Ports", "point"),
    ("places", "Populated places", "point"),
]
LAYER_IDS = {x[0] for x in LAYERS}
ATTRIBUTION = "Basemap: Natural Earth (public domain), naturalearthdata.com"
OSM_TILES = {
    "url": "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    "attribution": "© OpenStreetMap contributors (ODbL)",
    "max_zoom": 19,
    "warning": ("Online street tiles are downloaded from tile.openstreetmap.org. Every tile request tells that server "
                "which area you are viewing (and your IP address). Switch on only if case policy allows it."),
}
ACTIONS = {"online_tiles.enabled", "online_tiles.disabled", "export.png"}

_cache: dict[str, tuple[bytes, str, int]] = {}
_lock = threading.Lock()


def _ref(name: str):
    return resources.files("analyser.data").joinpath("basemap").joinpath(name)


def layer(layer_id: str) -> tuple[bytes, str, int]:
    """(raw bytes, sha256, feature count) of a bundled layer; cached after the first read."""
    if layer_id not in LAYER_IDS:
        raise KeyError(layer_id)
    hit = _cache.get(layer_id)
    if hit:
        return hit
    with _lock:
        hit = _cache.get(layer_id)
        if hit:
            return hit
        body = _ref(layer_id + ".json").read_bytes()
        n = body.count(b'"type":"Feature"')
        hit = (body, hashlib.sha256(body).hexdigest(), n)
        _cache[layer_id] = hit
        return hit


def online_allowed() -> bool:
    return os.environ.get("CA_MAP_ONLINE_TILES", "1").strip().lower() not in ("0", "false", "no", "off")


def manifest() -> dict:
    layers = []
    for lid, title, kind in LAYERS:
        try:
            body, sha, n = layer(lid)
        except (OSError, FileNotFoundError, ModuleNotFoundError):
            continue
        layers.append({"id": lid, "title": title, "kind": kind, "features": n, "bytes": len(body), "sha256": sha,
                       "url": f"/api/basemap/layers/{lid}.json"})
    return {"version": VERSION, "layers": layers, "attribution": ATTRIBUTION, "licence_url": "/api/basemap/licence",
            "detail_bbox": DETAIL_BBOX, "crs": "EPSG:4326 (WGS 84 lon/lat); drawn in Web Mercator",
            "boundary_note": ("Boundaries are illustrative (Natural Earth, India point of view) and are not an "
                              "authoritative survey; Survey of India maps are authoritative for India."),
            "online_tiles": {**OSM_TILES, "allowed": online_allowed(), "default": False}}


@router.get("/basemap")
def get_manifest():
    return manifest()


@router.get("/basemap/layers/{name}")
def get_layer(name: str, request: Request):
    lid = name[:-5] if name.endswith(".json") else name
    try:
        body, sha, _n = layer(lid)
    except KeyError:
        raise HTTPException(404, f"Unknown basemap layer {lid!r}") from None
    except (OSError, FileNotFoundError):
        raise HTTPException(404, f"Basemap layer {lid!r} is not installed") from None
    etag = f'"{sha}"'
    headers = {"ETag": etag, "Cache-Control": "private, max-age=86400", "X-Content-SHA256": sha}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/geo+json", headers=headers)


@router.get("/basemap/licence")
def get_licence():
    try:
        text = _ref("BASEMAP_LICENSE.txt").read_text(encoding="utf-8")
    except (OSError, FileNotFoundError):
        raise HTTPException(404, "Basemap licence file missing") from None
    return Response(text, media_type="text/plain; charset=utf-8")


class MapEvent(BaseModel):
    case: str
    action: str
    detail: dict | None = None


def _audit(request: Request, c: str, action: str, detail: dict | None):
    st = state_of(request)
    with st.ro(c) as case:
        path = case.path
    st.audit(path, action, actor_of(request), None, detail or None)


@router.post("/map/events")
def map_event(body: MapEvent, request: Request):
    """Audit a map action. Not under /cases/{c}/ on purpose: it changes nothing in the case (like a CSV export's
    audit record), so it must also work for read-only portable cases."""
    if body.action not in ACTIONS - {"export.png"}:
        raise HTTPException(400, f"Invalid action {body.action!r}; expected online_tiles.enabled or online_tiles.disabled")
    if body.action == "online_tiles.enabled" and not online_allowed():
        raise HTTPException(403, "Online map tiles are disabled by the administrator (CA_MAP_ONLINE_TILES=0)")
    detail = body.detail or {}
    if len(json.dumps(detail, sort_keys=True)) > 4000:
        raise HTTPException(400, "detail too large")
    _audit(request, body.case, f"map.{body.action}", detail)
    return {"ok": True, "action": f"map.{body.action}"}


# ------------------------------------------------------------------------------------------ PNG export
PNG_SIG = b"\x89PNG\r\n\x1a\n"
MAX_PNG = 40 * 1024 * 1024
_pngs: "OrderedDict[str, tuple[bytes, str]]" = OrderedDict()
_png_lock = threading.Lock()


@router.post("/map/png")
async def map_png(request: Request, case: str, name: str = "map.png", detail: str | None = None):
    """Receive the PNG the map rendered (current view + legend + attribution + scale bar), audit it with its
    SHA-256 (``map.export.png``) and hand back a URL the desktop shell can copy to the file the examiner picks."""
    body = await request.body()
    if len(body) > MAX_PNG:
        raise HTTPException(413, "PNG too large")
    if not body.startswith(PNG_SIG):
        raise HTTPException(400, "Body is not a PNG image")
    try:
        det = json.loads(detail) if detail else {}
    except ValueError:
        raise HTTPException(400, "detail must be JSON") from None
    if not isinstance(det, dict) or len(json.dumps(det)) > 8000:
        raise HTTPException(400, "detail must be a small JSON object")
    sha = hashlib.sha256(body).hexdigest()
    safe = re.sub(r"[^\w.-]+", "_", name)[:120] or "map.png"
    if not safe.lower().endswith(".png"):
        safe += ".png"
    _audit(request, case, "map.export.png", {**det, "sha256": sha, "bytes": len(body), "file": safe})
    token = secrets.token_urlsafe(16)
    with _png_lock:
        _pngs[token] = (body, safe)
        while len(_pngs) > 8:
            _pngs.popitem(last=False)
    return {"url": f"/api/map/png/{token}", "sha256": sha, "bytes": len(body), "name": safe}


@router.get("/map/png/{token}")
def map_png_get(token: str):
    with _png_lock:
        hit = _pngs.get(token)
    if not hit:
        raise HTTPException(404, "Export expired - export the map again")
    body, name = hit
    return Response(body, media_type="image/png",
                    headers={"Content-Disposition": f'attachment; filename="{name}"',
                             "X-Content-SHA256": hashlib.sha256(body).hexdigest()})


# ------------------------------------------------------------------------------------------ map points
KINDS = ("photo", "video", "visit", "trip", "fix", "chat", "ufdr")
POINT_COLUMNS = ["artifact_id", "item_id", "lat", "lon", "t", "source", "kind", "custodian", "evidence_id",
                 "end_lat", "end_lon", "is_duplicate"]


def kind_of(rec: dict) -> str:
    """Marker kind of a location record (presentation only; the record's own source/kind fields are unchanged)."""
    src = rec.get("source")
    if src == "exif":
        return "photo"
    if src == "video":
        return "video"
    if src == "chat":
        return "chat"
    if src == "ufdr":
        return "ufdr"
    if src == "takeout":
        k = rec.get("kind")
        return k if k in ("visit", "trip") else ("fix" if k == "point" else "photo")
    return "fix"


@router.get("/cases/{c}/map/points")
def map_points(c: str, request: Request, custodian: str | None = None, date_from: str | None = None,
               date_to: str | None = None, source: str | None = None, evidence_id: int | None = None):
    """Every location record matching the Locations filters, as compact rows for the map (no nearest-place lookup;
    the map asks /locations?item_id= for the full record of a clicked marker). Same records as /locations."""
    from analyser.features import locations as loc
    cust, df, dt, srcs = loc._filters(custodian, date_from, date_to, source)
    with state_of(request).ro(c) as case:
        recs = loc.collect(case.db, cust, df, dt, None, None, evidence_id)
    counts: dict[str, int] = {}
    for r in recs:
        counts[r["source"]] = counts.get(r["source"], 0) + 1
    if srcs:
        recs = [r for r in recs if r["source"] in srcs]
    names: list[str] = []
    idx: dict[str, int] = {}
    rows = []
    kinds = {k: 0 for k in KINDS}
    for r in recs:
        cn = r.get("custodian")
        ci = None
        if cn:
            ci = idx.get(cn)
            if ci is None:
                ci = idx[cn] = len(names)
                names.append(cn)
        k = kind_of(r)
        kinds[k] = kinds.get(k, 0) + 1
        ts = r.get("_ts")
        rows.append([r["artifact_id"], r["item_id"], r["lat"], r["lon"], None if ts is None else round(ts, 3),
                     r["source"], k, ci, r.get("evidence_id"), r.get("end_lat"), r.get("end_lon"),
                     1 if r.get("is_duplicate") else 0])
    return {"total": len(rows), "sources": counts, "kinds": kinds, "custodians": names, "columns": POINT_COLUMNS,
            "rows": rows}
