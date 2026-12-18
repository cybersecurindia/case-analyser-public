"""Rebuild the offline basemap (analyser/data/basemap/*.json) from Natural Earth GeoJSON (public domain).

Not imported at runtime. Kept so the bundled basemap can be reproduced and verified (see BASEMAP_LICENSE.txt for the
exact source commit and the SHA-256 of every downloaded file):

    C=ca96624a56bd078437bca8184e78163e5039ad19
    for f in ne_10m_admin_0_countries_ind ne_10m_admin_1_states_provinces ne_10m_roads \\
             ne_10m_railroads ne_10m_airports ne_10m_ports ne_10m_lakes ne_10m_rivers_lake_centerlines; do
      curl -L -o $f.geojson https://raw.githubusercontent.com/nvkelso/natural-earth-vector/$C/geojson/$f.geojson
    done
    python analyser/data/basemap/_build_basemap.py <download dir> analyser/data/basemap

Requires shapely (build time only). The output is plain GeoJSON (RFC 7946, WGS 84 lon/lat) with:
  * India and its neighbours (the DETAIL box) at 1:10m scale, lightly simplified, coordinates rounded to 1e-3 deg;
  * the rest of the world coarser (1:50m countries, major roads / railways only), rounded to 1e-2 deg.
Populated places are taken from analyser/data/places.csv (same Natural Earth source as the gazetteer).
Output is deterministic (features sorted, keys sorted, no whitespace).
"""
from __future__ import annotations

import csv
import json
import os
import sys

from shapely.geometry import MultiPolygon, box, mapping, shape

DETAIL = box(60.0, 5.0, 98.5, 38.0)          # lon/lat box: India, Pakistan, Nepal, Bhutan, Bangladesh, Sri Lanka ...
DETAIL_A3 = {"IND", "PAK", "NPL", "BTN", "BGD", "LKA", "MDV", "AFG", "MMR"}


def _load(d: str, name: str) -> list[dict]:
    with open(os.path.join(d, name + ".geojson"), encoding="utf-8") as f:
        return json.load(f)["features"]


def _round(coords, nd: int):
    if isinstance(coords, (list, tuple)) and coords and isinstance(coords[0], (int, float)):
        return [round(coords[0], nd), round(coords[1], nd)]
    out = []
    prev = None
    for c in coords:
        r = _round(c, nd)
        if r != prev or not (r and isinstance(r[0], (int, float))):   # drop consecutive duplicates after rounding
            out.append(r)
        prev = r
    return out


def _geom(g, tol: float, nd: int):
    if g is None or g.is_empty:
        return None
    s = g.simplify(tol, preserve_topology=True) if tol else g
    if s.is_empty:
        return None
    m = mapping(s)
    coords = _round(json.loads(json.dumps(m["coordinates"])), nd)
    if m["type"] in ("LineString",) and len(coords) < 2:
        return None
    if m["type"] == "MultiLineString":
        coords = [c for c in coords if len(c) >= 2]
        if not coords:
            return None
    if m["type"] == "Polygon":
        coords = [r for r in coords if len(r) >= 4]
        if not coords:
            return None
    if m["type"] == "MultiPolygon":
        coords = [[r for r in p if len(r) >= 4] for p in coords]
        coords = [p for p in coords if p]
        if not coords:
            return None
    return {"type": m["type"], "coordinates": coords}


def _fc(feats: list[dict], key) -> dict:
    feats.sort(key=key)
    return {"type": "FeatureCollection", "features": feats}


def _feat(geom, props: dict) -> dict:
    return {"type": "Feature", "properties": {k: v for k, v in props.items() if v not in (None, "", -99, "-99")},
            "geometry": geom}


def _drop_islets(g, min_area: float):
    """Outside South Asia, drop polygon parts smaller than min_area square degrees (keeps the largest part)."""
    if g.geom_type != "MultiPolygon":
        return g
    parts = sorted(g.geoms, key=lambda x: -x.area)
    keep = [parts[0]] + [x for x in parts[1:] if x.area >= min_area]
    return MultiPolygon(keep) if len(keep) > 1 else keep[0]


def countries(d: str) -> dict:
    """Country outlines from Natural Earth's India point-of-view edition (ne_10m_admin_0_countries_ind): the
    boundaries of India are drawn as India claims them. South Asia at 1:10m detail, the rest coarser."""
    out = []
    for f in _load(d, "ne_10m_admin_0_countries_ind"):
        p = f["properties"]
        a3 = p["ADM0_A3"]
        g = shape(f["geometry"])
        if a3 in DETAIL_A3:
            geom = _geom(g, 0.004, 3)
        elif g.intersects(DETAIL):
            geom = _geom(g, 0.01, 3)
        else:
            geom = _geom(_drop_islets(g, 0.02), 0.04, 2)
        if geom:
            out.append(_feat(geom, {"name": p.get("NAME"), "a3": a3, "iso_a2": p.get("ISO_A2_EH") or p.get("ISO_A2"),
                                    "detail": a3 in DETAIL_A3 or None}))
    return _fc(out, lambda f: f["properties"]["a3"])


def admin1(d: str) -> dict:
    out = []
    for f in _load(d, "ne_10m_admin_1_states_provinces"):
        p = f["properties"]
        a3 = p.get("adm0_a3")
        g = shape(f["geometry"])
        if a3 in DETAIL_A3:
            geom = _geom(g, 0.004, 3)
        elif g.intersects(DETAIL):
            geom = _geom(g, 0.01, 3)
        else:
            continue                                   # outside South Asia: country outlines only (size budget)
        if geom:
            out.append(_feat(geom, {"name": p.get("name"), "a3": a3, "country": p.get("admin"),
                                    "iso": p.get("iso_3166_2"), "type": p.get("type_en"), "ne_id": p.get("ne_id")}))
    return _fc(out, lambda f: (f["properties"]["a3"], f["properties"].get("iso") or "", f["properties"].get("ne_id", 0)))


_ROAD_T = {"Major Highway": "major", "Beltway": "major", "Bypass": "major", "Secondary Highway": "secondary",
           "Road": "road", "Unknown": "road", "Track": "road", "Ferry Route": "ferry", "Ferry, seasonal": "ferry"}


def roads(d: str) -> dict:
    out = []
    for i, f in enumerate(_load(d, "ne_10m_roads")):
        p = f["properties"]
        t = _ROAD_T.get(p.get("type"), "road")
        g = shape(f["geometry"])
        sr = int(p.get("scalerank") or 10)
        if g.intersects(DETAIL):
            geom = _geom(g.intersection(DETAIL.buffer(2)), 0.002, 3)
        elif t == "major" and sr <= 4:
            geom = _geom(g, 0.02, 2)
        else:
            continue
        if geom:
            out.append(_feat(geom, {"t": t, "sr": sr, "name": p.get("name") or p.get("label") or None,
                                    "id": p.get("rwdb_rd_id") or i}))
    return _fc(out, lambda f: (f["properties"]["sr"], str(f["properties"]["id"])))


def railways(d: str) -> dict:
    out = []
    for i, f in enumerate(_load(d, "ne_10m_railroads")):
        p = f["properties"]
        g = shape(f["geometry"])
        sr = int(p.get("scalerank") or 10)
        if g.intersects(DETAIL):
            geom = _geom(g.intersection(DETAIL.buffer(2)), 0.002, 3)
        elif sr <= 3:
            geom = _geom(g, 0.02, 2)
        else:
            continue
        if geom:
            out.append(_feat(geom, {"sr": sr, "id": p.get("rwdb_rr_id") or i}))
    return _fc(out, lambda f: (f["properties"]["sr"], str(f["properties"]["id"])))


def water(d: str) -> dict:
    out = []
    for f in _load(d, "ne_10m_lakes"):
        p = f["properties"]
        g = shape(f["geometry"])
        sr = int(p.get("scalerank") or 10)
        if not (g.intersects(DETAIL) or sr <= 2):
            continue
        geom = _geom(g, 0.004 if g.intersects(DETAIL) else 0.02, 3)
        if geom:
            out.append(_feat(geom, {"k": "lake", "name": p.get("name"), "sr": sr, "ne_id": p.get("ne_id")}))
    for f in _load(d, "ne_10m_rivers_lake_centerlines"):
        p = f["properties"]
        g = shape(f["geometry"])
        sr = int(p.get("scalerank") or 10)
        if not (g.intersects(DETAIL) or sr <= 3):
            continue
        geom = _geom(g, 0.004 if g.intersects(DETAIL) else 0.02, 3)
        if geom:
            out.append(_feat(geom, {"k": "river", "name": p.get("name"), "sr": sr, "ne_id": p.get("ne_id")}))
    return _fc(out, lambda f: (f["properties"]["k"], f["properties"].get("ne_id") or 0))


def _points(feats, props) -> list[dict]:
    out = []
    for f in feats:
        lon, lat = f["geometry"]["coordinates"][:2]
        out.append(_feat({"type": "Point", "coordinates": [round(lon, 5), round(lat, 5)]}, props(f["properties"])))
    return out


def airports(d: str) -> dict:
    out = _points(_load(d, "ne_10m_airports"),
                  lambda p: {"name": p.get("name"), "iata": p.get("iata_code"), "type": p.get("type"),
                             "sr": p.get("scalerank"), "ne_id": p.get("ne_id")})
    return _fc(out, lambda f: f["properties"].get("ne_id") or 0)


def ports(d: str) -> dict:
    out = _points(_load(d, "ne_10m_ports"),
                  lambda p: {"name": p.get("name"), "sr": p.get("scalerank"), "ne_id": p.get("ne_id")})
    return _fc(out, lambda f: f["properties"].get("ne_id") or 0)


def places(csv_path: str) -> dict:
    out = []
    with open(csv_path, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            out.append(_feat({"type": "Point", "coordinates": [round(float(r["lon"]), 5), round(float(r["lat"]), 5)]},
                             {"name": r["name"], "admin": r["admin1"], "cc": r["country_code"],
                              "pop": int(r["population"] or 0), "ne_id": int(r["ne_id"])}))
    return _fc(out, lambda f: (-f["properties"].get("pop", 0), f["properties"]["ne_id"]))


LAYERS = {"countries": countries, "admin1": admin1, "water": water, "roads": roads, "railways": railways,
          "airports": airports, "ports": ports}


def main(src: str, dst: str) -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    built = {name: fn(src) for name, fn in LAYERS.items()}
    built["places"] = places(os.path.join(here, "..", "places.csv"))
    for name, fc in built.items():
        path = os.path.join(dst, name + ".json")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(fc, f, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        print(f"{name:10s} {len(fc['features']):6d} features {os.path.getsize(path):9d} bytes")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
