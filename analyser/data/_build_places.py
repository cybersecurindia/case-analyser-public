"""Rebuild analyser/data/places.csv from the Natural Earth populated places GeoJSON (public domain).

Not imported at runtime. Kept so the bundled gazetteer can be reproduced and verified:

    curl -L -o ne.geojson https://raw.githubusercontent.com/nvkelso/natural-earth-vector/<commit>/geojson/ne_10m_populated_places_simple.geojson
    python -I analyser/data/_build_places.py ne.geojson analyser/data/places.csv

Columns: ne_id, name, admin1, country_code, country, lat, lon, population
  * lat/lon are the feature's point geometry (WGS 84), as published (no rounding)
  * admin1 = adm1name, country_code = iso_a2 ('-99' -> empty), country = adm0name, population = pop_max
  * rows sorted by ne_id (Natural Earth's stable feature id) so the output is deterministic
"""
from __future__ import annotations

import csv
import json
import sys

COLUMNS = ["ne_id", "name", "admin1", "country_code", "country", "lat", "lon", "population"]


def convert(src: str, dst: str) -> int:
    with open(src, encoding="utf-8") as f:
        fc = json.load(f)
    rows = []
    for feat in fc["features"]:
        p = feat["properties"]
        lon, lat = feat["geometry"]["coordinates"][:2]
        iso = p.get("iso_a2") or ""
        rows.append([int(p["ne_id"]), (p.get("name") or "").strip(), (p.get("adm1name") or "").strip(),
                     "" if iso == "-99" else iso, (p.get("adm0name") or "").strip(), repr(float(lat)),
                     repr(float(lon)), int(p.get("pop_max") or 0)])
    rows.sort(key=lambda r: r[0])
    with open(dst, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLUMNS)
        w.writerows(rows)
    return len(rows)


if __name__ == "__main__":
    print(convert(sys.argv[1], sys.argv[2]), "places written")
