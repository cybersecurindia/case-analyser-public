"""Rebuild the bundled gazetteers from pinned upstream files. Not imported at runtime.

    C=ca96624a56bd078437bca8184e78163e5039ad19   # nvkelso/natural-earth-vector (public domain)
    R=156e9ffa0775a91f3d58d7f9e641df0848b16bc7   # razorpay/ifsc (MIT)
    curl -L -o adm1.geojson https://raw.githubusercontent.com/nvkelso/natural-earth-vector/$C/geojson/ne_10m_admin_1_states_provinces.geojson
    curl -L -o pp.geojson   https://raw.githubusercontent.com/nvkelso/natural-earth-vector/$C/geojson/ne_10m_populated_places.geojson
    curl -L -o banknames.json https://raw.githubusercontent.com/razorpay/ifsc/$R/src/banknames.json
    python -I analyser/data/gazetteers/_build.py <dir with the three files> analyser/data/gazetteers

Outputs (UTF-8, LF, deterministic order):
  in_states.csv     iso_3166_2,name,name_hi,type      Indian states / union territories (Natural Earth admin-1)
  in_places_hi.csv  ne_id,name,name_hi                Indian populated places with their Hindi name
  ifsc_banks.csv    code,name                         4-letter IFSC bank codes
upi_handles.txt is hand-maintained (see LICENCES.txt) and is not produced by this script.
"""
from __future__ import annotations

import csv
import json
import os
import sys


def _write(path, header, rows):
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header)
        w.writerows(rows)
    return len(rows)


def main(src: str, dst: str) -> None:
    with open(os.path.join(src, "adm1.geojson"), encoding="utf-8") as f:
        adm = [x["properties"] for x in json.load(f)["features"]]
    rows = sorted((p["iso_3166_2"], p["name"].strip(), (p.get("name_hi") or "").strip(), p.get("type_en") or "")
                  for p in adm if p.get("iso_a2") == "IN")
    print("in_states.csv", _write(os.path.join(dst, "in_states.csv"), ["iso_3166_2", "name", "name_hi", "type"], rows))
    with open(os.path.join(src, "pp.geojson"), encoding="utf-8") as f:
        pp = [x["properties"] for x in json.load(f)["features"]]
    rows = sorted((int(p["NE_ID"]), p["NAME"].strip(), (p.get("NAME_HI") or "").strip())
                  for p in pp if p.get("ISO_A2") == "IN")
    print("in_places_hi.csv", _write(os.path.join(dst, "in_places_hi.csv"), ["ne_id", "name", "name_hi"], rows))
    with open(os.path.join(src, "banknames.json"), encoding="utf-8") as f:
        banks = json.load(f)
    rows = sorted((k, v.strip()) for k, v in banks.items() if len(k) == 4 and k.isalnum())
    print("ifsc_banks.csv", _write(os.path.join(dst, "ifsc_banks.csv"), ["code", "name"], rows))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
