"""Offline basemap for the Locations map (analyser/features/basemap.py, analyser/data/basemap/)."""
from __future__ import annotations

import hashlib
import json
import os
import time
from importlib import resources

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import basemap as B

PNG_1PX = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def _layer(name: str) -> dict:
    return json.loads(resources.files("analyser.data").joinpath("basemap", name + ".json").read_bytes())


def _bbox(geom) -> tuple[float, float, float, float]:
    xs, ys = [], []

    def walk(c):
        if isinstance(c[0], (int, float)):
            xs.append(c[0]); ys.append(c[1])
        else:
            for x in c:
                walk(x)
    walk(geom["coordinates"])
    return min(xs), min(ys), max(xs), max(ys)


# ------------------------------------------------------------------------------------------- bundled data
def test_layers_bundled_small_and_documented():
    total = 0
    lic = resources.files("analyser.data").joinpath("basemap", "BASEMAP_LICENSE.txt").read_text(encoding="utf-8")
    assert "public domain" in lic.lower() and "ca96624a56bd078437bca8184e78163e5039ad19" in lic
    assert "ne_10m_admin_0_countries_ind.geojson" in lic and "OpenStreetMap" in lic
    for lid, _title, _kind in B.LAYERS:
        raw = resources.files("analyser.data").joinpath("basemap", lid + ".json").read_bytes()
        total += len(raw)
        assert hashlib.sha256(raw).hexdigest() in lic, f"{lid}: SHA-256 not recorded in BASEMAP_LICENSE.txt"
    assert total < 6 * 1024 * 1024, f"basemap is {total} bytes"


@pytest.mark.parametrize("lid,kinds", [("countries", {"Polygon", "MultiPolygon"}), ("admin1", {"Polygon", "MultiPolygon"}),
                                       ("roads", {"LineString", "MultiLineString"}), ("railways", {"LineString", "MultiLineString"}),
                                       ("water", {"Polygon", "MultiPolygon", "LineString", "MultiLineString"}),
                                       ("airports", {"Point"}), ("ports", {"Point"}), ("places", {"Point"})])
def test_layers_are_valid_geojson(lid, kinds):
    fc = _layer(lid)
    assert fc["type"] == "FeatureCollection" and fc["features"]
    for f in fc["features"]:
        assert f["type"] == "Feature" and isinstance(f["properties"], dict)
        g = f["geometry"]
        assert g["type"] in kinds
        x0, y0, x1, y1 = _bbox(g)
        assert -180 <= x0 <= x1 <= 180 and -90 <= y0 <= y1 <= 90
        if g["type"] == "Polygon":
            assert all(len(r) >= 4 and r[0] == r[-1] for r in g["coordinates"])
        if g["type"] == "MultiPolygon":
            assert all(len(r) >= 4 and r[0] == r[-1] for p in g["coordinates"] for r in p)
        if g["type"] in ("LineString", "MultiLineString"):
            parts = [g["coordinates"]] if g["type"] == "LineString" else g["coordinates"]
            assert all(len(p) >= 2 for p in parts)


def test_india_detail_present():
    states = {f["properties"]["name"] for f in _layer("admin1")["features"] if f["properties"]["a3"] == "IND"}
    for s in ("Maharashtra", "Delhi", "Tamil Nadu", "Uttar Pradesh", "West Bengal", "Kerala", "Ladakh",
              "Jammu and Kashmir", "Telangana", "Andaman and Nicobar", "Goa", "Karnataka"):
        assert s in states
    assert len(states) == 36                                   # 28 states + 8 union territories
    india = [f for f in _layer("countries")["features"] if f["properties"]["a3"] == "IND"]
    assert len(india) == 1 and india[0]["properties"].get("detail") is True
    x0, y0, x1, y1 = _bbox(india[0]["geometry"])
    assert 68 <= x0 <= 69 and 97 <= x1 <= 98 and 6 <= y0 <= 8 and 35 <= y1 <= 37.2   # incl. India's claimed north
    roads = [f for f in _layer("roads")["features"] if 68 <= _bbox(f["geometry"])[0] <= 97 and 8 <= _bbox(f["geometry"])[1] <= 36]
    assert len(roads) > 1000 and {"major", "road"} <= {f["properties"]["t"] for f in roads}
    iata = {f["properties"].get("iata") for f in _layer("airports")["features"]}
    assert {"BOM", "DEL", "MAA", "BLR", "CCU"} <= iata
    names = {f["properties"]["name"] for f in _layer("places")["features"]}
    assert {"Mumbai", "Delhi", "Kolkata", "Chennai", "Bengaluru"} & names


# ------------------------------------------------------------------------------------------- API
def test_basemap_endpoints(tmp_path):
    with TestClient(create_app(str(tmp_path / "ws"))) as cl:
        m = cl.get("/api/basemap").json()
        assert [x["id"] for x in m["layers"]] == [x[0] for x in B.LAYERS]
        assert "Natural Earth" in m["attribution"] and m["detail_bbox"] == B.DETAIL_BBOX
        ot = m["online_tiles"]
        assert ot["default"] is False and ot["allowed"] is True and "tile.openstreetmap.org" in ot["url"]
        assert "viewing" in ot["warning"]
        assert sum(x["bytes"] for x in m["layers"]) < 6 * 1024 * 1024
        for x in m["layers"]:
            r = cl.get(x["url"], headers={"Accept-Encoding": "gzip"})
            assert r.status_code == 200 and r.headers["content-type"].startswith("application/geo+json")
            assert hashlib.sha256(r.content).hexdigest() == x["sha256"] == r.headers["x-content-sha256"]
            assert len(r.content) == x["bytes"] and len(r.json()["features"]) == x["features"]
            r2 = cl.get(x["url"], headers={"If-None-Match": r.headers["etag"]})
            assert r2.status_code == 304
        assert cl.get("/api/basemap/layers/nope.json").status_code == 404
        assert cl.get("/api/basemap/layers/..%2Fplaces.json").status_code == 404
        lic = cl.get("/api/basemap/licence")
        assert lic.status_code == 200 and "public domain" in lic.text.lower()


def test_online_tiles_can_be_forbidden(tmp_path, monkeypatch):
    monkeypatch.setenv("CA_MAP_ONLINE_TILES", "0")
    ws = tmp_path / "ws"
    case = Case.create(str(ws), "Map Policy", examiner="DC Test")
    cid = case.id
    case.close()
    with TestClient(create_app(str(ws))) as cl:
        assert cl.get("/api/basemap").json()["online_tiles"]["allowed"] is False
        r = cl.post("/api/map/events", json={"case": cid, "action": "online_tiles.enabled"})
        assert r.status_code == 403


# ------------------------------------------------------------------------------------------- map points + audit
@pytest.fixture()
def mapcase(tmp_path):
    ws = tmp_path / "ws"
    case = Case.create(str(ws), "Map Test", examiner="DC Test")
    db = case.db
    alice, bob = case.custodian_id("Alice"), case.custodian_id("Bob")
    now = time.time()
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status) VALUES (1,'ev1','/x',?,?,'done')",
               (alice, now))
    for iid, name, cust, cat in ((1, "photo.jpg", alice, "Picture"), (2, "clip.mp4", bob, "Video"),
                                 (3, "Records.json", alice, "Data File"), (4, "chat.txt", bob, "Chat")):
        db.execute("INSERT INTO items(id, evidence_id, custodian_id, vpath, name, ext, category) VALUES (?,?,?,?,?,?,?)",
                   (iid, 1, cust, f"ev1:/{name}", name, name.rsplit(".", 1)[-1], cat))
    t0 = 1710396912.0

    def art(aid, iid, typ, ts, data, loc):
        db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES (?,?,?,?,?,?,?,?)",
                   (aid, iid, typ, "x", ts, "t", json.dumps(data), loc))
    art(10, 1, "media.gps", t0, {"lat": 19.07, "lon": 72.87}, "exif:gps")
    art(11, 2, "media.gps", t0 + 60, {"lat": 28.61, "lon": 77.2}, "moov:udta")
    art(12, 3, "location.trip", t0 + 120, {"lat": 19.0, "lon": 72.8, "end_lat": 18.5, "end_lon": 73.8, "mode": "IN_VEHICLE"},
        "takeout:timelineObjects[0]")
    art(13, 3, "location.visit", t0 + 180, {"lat": 18.52, "lon": 73.85, "name": "Pune station"}, "takeout:timelineObjects[1]")
    art(14, 3, "location.point", t0 + 240, {"lat": 18.53, "lon": 73.86}, "takeout:locations[0]")
    art(15, 4, "chat.message", None, {"text": "see https://maps.google.com/?q=12.97,77.59"}, "line=1")
    db.commit()
    case.close()
    return str(ws), case.id


def test_map_points(mapcase):
    ws, cid = mapcase
    with TestClient(create_app(ws)) as cl:
        r = cl.get(f"/api/cases/{cid}/map/points")
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["columns"] == B.POINT_COLUMNS and d["total"] == 6
        col = {c: i for i, c in enumerate(d["columns"])}
        by = {row[col["artifact_id"]]: row for row in d["rows"]}
        assert {a: by[a][col["kind"]] for a in by} == {10: "photo", 11: "video", 12: "trip", 13: "visit", 14: "fix", 15: "chat"}
        assert (by[12][col["end_lat"]], by[12][col["end_lon"]]) == (18.5, 73.8)
        assert by[15][col["t"]] is None and by[10][col["t"]] == 1710396912.0
        assert d["custodians"][by[11][col["custodian"]]] == "Bob"
        assert d["kinds"]["trip"] == 1 and d["sources"] == {"exif": 1, "video": 1, "takeout": 3, "chat": 1}
        # same filters as the Locations list, same records
        for q in ({"custodian": "Bob"}, {"source": "takeout"}, {"date_from": "2024-03-14T06:16:00Z"}, {"evidence_id": 1}):
            ids = sorted(r[0] for r in cl.get(f"/api/cases/{cid}/map/points", params=q).json()["rows"])
            ref = sorted(x["artifact_id"] for x in cl.get(f"/api/cases/{cid}/locations", params=q).json()["items"])
            assert ids == ref, q
        assert cl.get(f"/api/cases/{cid}/map/points", params={"source": "gps"}).status_code == 400


def test_map_audit_events_and_png_export(mapcase):
    ws, cid = mapcase
    with TestClient(create_app(ws)) as cl:
        h = {"X-Examiner": "DC Test"}
        assert cl.post("/api/map/events", json={"case": cid, "action": "online_tiles.enabled", "detail": {"tile_server": "osm"}},
                       headers=h).status_code == 200
        assert cl.post("/api/map/events", json={"case": cid, "action": "online_tiles.disabled"}, headers=h).status_code == 200
        assert cl.post("/api/map/events", json={"case": cid, "action": "delete.everything"}).status_code == 400
        assert cl.post("/api/map/png", params={"case": cid}, content=b"not a png").status_code == 400
        r = cl.post("/api/map/png", params={"case": cid, "name": "../evil name.png", "detail": json.dumps({"zoom": 5})},
                    content=PNG_1PX, headers={**h, "Content-Type": "image/png"})
        assert r.status_code == 200, r.text
        up = r.json()
        assert up["sha256"] == hashlib.sha256(PNG_1PX).hexdigest() and up["name"] == ".._evil_name.png"
        got = cl.get(up["url"])
        assert got.status_code == 200 and got.content == PNG_1PX and got.headers["content-type"] == "image/png"
        assert 'filename=".._evil_name.png"' in got.headers["content-disposition"]
        assert cl.get("/api/map/png/unknown").status_code == 404
        cl.app.state.ca.audit_flush()
    case = Case(os.path.join(ws, cid + ".case"))
    try:
        rows = case.db.execute("SELECT action, actor, detail FROM audit WHERE action LIKE 'map.%' ORDER BY id").fetchall()
    finally:
        case.close()
    assert [r[0] for r in rows] == ["map.online_tiles.enabled", "map.online_tiles.disabled", "map.export.png"]
    assert all(r[1] == "DC Test" for r in rows)
    det = json.loads(rows[2][2])
    assert det["sha256"] == hashlib.sha256(PNG_1PX).hexdigest() and det["zoom"] == 5 and det["bytes"] == len(PNG_1PX)
