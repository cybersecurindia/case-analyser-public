"""§7 Locations: bundled gazetteer, exact nearest-place lookup, chat map links, API + CSV, demo case."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import random
import shutil
import subprocess
import sys
import time
from importlib import resources

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import locations as L

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


# ------------------------------------------------------------------ shared demo case (one per pytest session)
def _run(*args):
    r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True,
                       timeout=900)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-4000:]
    return r.stdout


def demo_case(tmp_path_factory) -> tuple[str, str]:
    """Operation Silver Harbour demo data ingested with custodians (shared by the feature test modules)."""
    base = tmp_path_factory.getbasetemp()
    data, ws, marker = base / "shared_demo_data", base / "shared_demo_ws", base / "shared_demo_ws.ready"
    if marker.exists():
        return str(ws), marker.read_text().strip()
    if not (data / "README_DEMO.txt").exists():
        _run("demo-data", "--out", str(data))
    shutil.rmtree(ws, ignore_errors=True)
    cid = _run("create-case", "--workspace", str(ws), "--name", "Silver Harbour", "--examiner", "DC Test").strip()
    for folder, cust in (("Phone_Extraction_Sam_Okoro", "Sam Okoro"), ("Custodian_A_Ravi_Mehta", "Ravi Mehta"),
                         ("Custodian_B_Laura_Finch", "Laura Finch"), ("Seized_USB_Drive", None)):
        args = ["ingest", "--workspace", str(ws), "--case", cid, "--path", str(data / folder), "--no-ocr",
                "--password", "Harbour2024!"]
        if cust:
            args += ["--custodian", cust]
        _run(*args)
    marker.write_text(cid)
    return str(ws), cid


# ------------------------------------------------------------------ gazetteer
def test_gazetteer_is_bundled_with_attribution():
    rows = L.load_places()
    assert len(rows) == 7342
    assert len({r[0] for r in rows}) == len(rows)            # ne_id unique
    assert all(-90 <= r[5] <= 90 and -180 <= r[6] <= 180 for r in rows)
    lic = resources.files("analyser.data").joinpath("PLACES_LICENSE.txt").read_text(encoding="utf-8")
    assert "public domain" in lic.lower() and "naturalearthdata.com" in lic
    assert "ne_10m_populated_places_simple.geojson" in lic and "Retrieved:" in lic
    # the bundled file is byte-identical (modulo line endings) to the one documented in the licence file
    raw = resources.files("analyser.data").joinpath("places.csv").read_bytes().replace(b"\r\n", b"\n")
    assert hashlib.sha256(raw).hexdigest() in lic


def _brute(g, lat, lon):
    return min(((L.haversine_km(lat, lon, r[5], r[6]), -r[7], r[0]), i) for i, r in enumerate(g.rows))[1]


def test_nearest_is_exact_against_brute_force():
    g = L.gazetteer()
    rnd = random.Random(20261217)
    pts = [(90, 0), (-90, 0), (89.99, 179.99), (-89.9, -179.9), (0, 180), (0, -180), (0.0, 0.0), (65.5, -179.5),
           (-45, -140), (51.9536, 1.3086)]
    pts += [(rnd.uniform(-90, 90), rnd.uniform(-180, 180)) for _ in range(400)]
    pts += [(rnd.uniform(35, 60), rnd.uniform(-10, 30)) for _ in range(200)]   # dense area: many cells
    for lat, lon in pts:
        i, d = g.nearest(lat, lon)
        assert i == _brute(g, lat, lon), (lat, lon)
        assert d == pytest.approx(L.haversine_km(lat, lon, g.rows[i][5], g.rows[i][6]))


def test_haversine_reference_distance():
    # London (Charing Cross) - Paris (Notre-Dame): 343.5 km great-circle
    assert L.haversine_km(51.5074, -0.1278, 48.8566, 2.3522) == pytest.approx(343.5, abs=0.6)
    assert L.haversine_km(10, 20, 10, 20) == 0


@pytest.mark.parametrize("lat,lon,name,cc,lo,hi", [
    (51.9536, 1.3086, "Ipswich", "GB", 15.5, 16.6),       # Port of Felixstowe: Felixstowe itself is not in NE
    (51.9622, 1.3062, "Ipswich", "GB", 14.7, 15.7),       # Felixstowe dock gate
    (25.0112, 55.0617, "Jabal Ali", "AE", 5.9, 6.9),      # Jebel Ali port
    (25.2532, 55.3657, "Dubai", "AE", 8.5, 9.5),          # Dubai International Airport
    (51.5079, -0.0877, "London", "GB", 1.8, 2.6),         # London Bridge
    (18.9220, 72.8347, "Mumbai", "IN", 16.3, 17.3),       # Gateway of India
])
def test_known_places(lat, lon, name, cc, lo, hi):
    p = L.nearest_place(lat, lon)
    assert p["name"] == name and p["country_code"] == cc
    assert lo <= p["distance_km"] <= hi
    assert round(p["distance_km"] * 10) == p["distance_km"] * 10      # rounded to 0.1 km
    assert set(p) == {"name", "admin", "country", "country_code", "distance_km", "ne_id"}


def test_maps_url():
    assert L.maps_url(51.9536, 1.3086) == "https://www.openstreetmap.org/?mlat=51.9536&mlon=1.3086#map=15/51.9536/1.3086"
    assert L.maps_url(-33.5, -70.25) == "https://www.openstreetmap.org/?mlat=-33.5&mlon=-70.25#map=15/-33.5/-70.25"


def test_chat_location_links():
    text = ("location: https://maps.google.com/?q=51.9622,1.3062 | https://www.google.com/maps/place/X/@25.0112,"
            "55.0617,15z | geo:18.922,72.8347 | https://maps.apple.com/?ll=51.5,-0.12&q=Pin | "
            "https://www.openstreetmap.org/?mlat=51.47&mlon=-0.4543#map=15 | https://maps.google.com/?q=Felixstowe+port"
            " | https://maps.google.com/?q=95.1,1.2 | https://maps.google.com/maps?q=51.95%2C1.31")
    found = L.chat_locations(text)
    assert [(a, b) for a, b, _, _ in found] == [(51.9622, 1.3062), (25.0112, 55.0617), (18.922, 72.8347),
                                                (51.5, -0.12), (51.47, -0.4543), (51.95, 1.31)]
    s, e = found[0][2], found[0][3]
    assert text[s:e] == "https://maps.google.com/?q=51.9622,1.3062"
    assert L.chat_locations("meet at the usual place, 51 north") == []


# ------------------------------------------------------------------ API on a synthetic case
@pytest.fixture()
def synth(tmp_path):
    ws = tmp_path / "ws"
    case = Case.create(str(ws), "Loc Test", examiner="DC Test")
    db = case.db
    alice, bob = case.custodian_id("Alice"), case.custodian_id("Bob")
    now = time.time()
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status) VALUES (1,'ev1','/x',?,?, 'done')",
               (alice, now))

    def item(iid, name, cust, cat, meta=None):
        db.execute("INSERT INTO items(id, evidence_id, custodian_id, vpath, name, ext, category, meta) "
                   "VALUES (?,?,?,?,?,?,?,?)", (iid, 1, cust, f"ev1:/{name}", name, name.rsplit(".", 1)[-1], cat,
                                                json.dumps(meta) if meta else None))

    def art(aid, iid, typ, ts, data, loc):
        db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES (?,?,?,?,?,?,?,?)",
                   (aid, iid, typ, "x", ts, "t", json.dumps(data), loc))

    item(1, "photo.jpg", alice, "Picture", {"exif": {"DateTimeOriginal": "2024:03:14 06:15:12"}})
    item(2, "clip.mp4", bob, "Video")
    item(3, "chat.txt", alice, "Chat", {"timezone": "device local time (stored as UTC)"})
    item(4, "bad.jpg", alice, "Picture")
    item(5, "notime.jpg", bob, "Picture", {"exif": {"DateTimeOriginal": "2024:01:01 10:00:00",
                                                    "OffsetTimeOriginal": "+04:00"}})
    t0 = 1710396912.0   # 2024-03-14T06:15:12Z
    art(10, 1, "media.gps", t0, {"lat": 51.9622, "lon": 1.3062, "alt": 12.5, "make": "Nexum", "model": "NX-12"},
        "exif:gps")
    art(11, 2, "media.gps", t0 + 3600, {"lat": 25.0112, "lon": 55.0617, "taken": t0 + 3600}, "moov:udta")
    art(12, 3, "chat.message", t0 + 60, {"chat": "Ravi", "sender": "Sam", "app": "WhatsApp",
                                         "text": "here: https://maps.google.com/?q=51.5079,-0.0877 now"}, "line=7")
    art(13, 3, "chat.message", t0 + 120, {"chat": "Ravi", "sender": "Ravi", "text": "google maps is down"}, "line=8")
    art(14, 4, "media.gps", t0, {"lat": 123.0, "lon": 1.0}, "exif:gps")            # invalid: skipped
    art(15, 5, "media.gps", None, {"lat": 18.922, "lon": 72.8347}, "exif:gps")      # no time: listed last
    db.commit()
    case.close()
    return str(ws), case.id


def test_locations_api(synth):
    ws, cid = synth
    with TestClient(create_app(ws)) as cl:
        r = cl.get(f"/api/cases/{cid}/locations")
        assert r.status_code == 200, r.text
        res = r.json()
        assert res["total"] == 4 and res["sources"] == {"exif": 2, "video": 1, "chat": 1, "takeout": 0, "mobile": 0, "other": 0}
        ids = [x["artifact_id"] for x in res["items"]]
        assert ids == [10, 12, 11, 15]                       # by time, unknown time last
        a, chat, vid, notime = res["items"]
        assert (a["lat"], a["lon"], a["alt"], a["source"], a["device"], a["custodian"]) == \
            (51.9622, 1.3062, 12.5, "exif", "Nexum NX-12", "Alice")
        assert a["ts"] == "2024-03-14T06:15:12Z" and a["locator"] == "exif:gps" and a["vpath"] == "ev1:/photo.jpg"
        assert "no time zone" in a["time_basis"]
        assert notime["time_basis"].startswith("EXIF DateTimeOriginal with UTC offset +04:00")
        assert a["place"]["name"] == "Ipswich" and a["place"]["distance_km"] == pytest.approx(15.2, abs=0.11)
        assert a["maps_url"] == L.maps_url(51.9622, 1.3062)
        assert vid["source"] == "video" and vid["place"]["name"] == "Jabal Ali" and vid["custodian"] == "Bob"
        assert chat["source"] == "chat" and chat["place"]["name"] == "London" and chat["sender"] == "Sam"
        txt = "here: https://maps.google.com/?q=51.5079,-0.0877 now"
        assert txt[chat["text_span"][0]:chat["text_span"][1]] == "https://maps.google.com/?q=51.5079,-0.0877"
        assert chat["locator"] == "line=7" and "device local time" in chat["time_basis"]
        assert notime["ts"] is None and notime["place"]["name"] == "Mumbai"
        # filters
        assert [x["artifact_id"] for x in cl.get(f"/api/cases/{cid}/locations", params={"custodian": "Bob"}).json()["items"]] == [11, 15]
        q = {"date_from": "2024-03-14T06:16:00Z", "date_to": "2024-03-14T08:00:00Z"}
        assert [x["artifact_id"] for x in cl.get(f"/api/cases/{cid}/locations", params=q).json()["items"]] == [12, 11]
        assert [x["artifact_id"] for x in cl.get(f"/api/cases/{cid}/locations", params={"source": "chat,video"}).json()["items"]] == [12, 11]
        assert [x["artifact_id"] for x in cl.get(f"/api/cases/{cid}/locations", params={"item_id": 2}).json()["items"]] == [11]
        p2 = cl.get(f"/api/cases/{cid}/locations", params={"page": 2, "page_size": 3}).json()
        assert p2["total"] == 4 and [x["artifact_id"] for x in p2["items"]] == [15]
        assert [x["artifact_id"] for x in cl.get(f"/api/cases/{cid}/locations", params={"dir": "desc"}).json()["items"]] == [15, 11, 12, 10]
        assert cl.get(f"/api/cases/{cid}/locations", params={"source": "gps"}).status_code == 400
        assert cl.get(f"/api/cases/{cid}/locations", params={"date_from": "yesterday"}).status_code == 400
        # CSV export
        r = cl.get(f"/api/cases/{cid}/locations.csv", headers={"X-Examiner": "DC Test"})
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
        assert "attachment" in r.headers["content-disposition"]
        assert hashlib.sha256(r.content).hexdigest() == r.headers["x-content-sha256"]
        rows = list(csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
        assert [int(x["artifact_id"]) for x in rows] == [10, 12, 11, 15]
        assert rows[0]["nearest_place"] == "Ipswich" and rows[0]["country_code"] == "GB"
        assert rows[0]["latitude"] == "51.9622" and rows[0]["altitude_m"] == "12.5" and rows[0]["custodian"] == "Alice"
        assert rows[1]["text_span"] == f"{chat['text_span'][0]}-{chat['text_span'][1]}"
        assert float(rows[2]["distance_km"]) == vid["place"]["distance_km"]
        cl.app.state.ca.audit_flush()
    case = Case(os.path.join(ws, cid + ".case"))
    try:
        rec = case.db.execute("SELECT actor, detail FROM audit WHERE action='locations.export'").fetchall()
    finally:
        case.close()
    assert len(rec) == 1 and rec[0][0] == "DC Test"
    assert json.loads(rec[0][1])["sha256"] == r.headers["x-content-sha256"] and json.loads(rec[0][1])["rows"] == 4


# ------------------------------------------------------------------ demo case (real ingest)
@pytest.mark.slow
def test_demo_locations(tmp_path_factory):
    sys.path.insert(0, ROOT)
    from demo import story
    ws, cid = demo_case(tmp_path_factory)
    with TestClient(create_app(ws)) as cl:
        res = cl.get(f"/api/cases/{cid}/locations", params={"page_size": 1000}).json()
        sam = cl.get(f"/api/cases/{cid}/locations", params={"custodian": "Sam Okoro"}).json()
    assert res["total"] >= 11 and res["sources"]["exif"] == res["total"]
    # Sam's phone: 11 camera photos with a GPS fix (demo/make_demo_data.py: photo_container + 10 camera roll)
    assert sam["total"] == 11
    assert all(x["device"] == "Nexum NX-12 Pro" and x["source"] == "exif" for x in sam["items"])
    by_name = {x["item_name"]: x for x in sam["items"]}
    gate = by_name["IMG_20240314_061512.jpg"]          # release photo at the Felixstowe dock gate
    glat, glon, _ = story.GPS["felixstowe_gate"]
    assert abs(gate["lat"] - glat) < 0.001 and abs(gate["lon"] - glon) < 0.001
    assert gate["place"]["name"] == "Ipswich" and gate["place"]["country"] == "United Kingdom"
    assert 14.5 < gate["place"]["distance_km"] < 16
    assert by_name["IMG_20240601_141500.jpg"]["place"]["name"] == "London"          # Heathrow
    assert by_name["IMG_20240413_151020.jpg"]["place"]["distance_km"] < 3            # London Bridge
    jebel = [x for x in res["items"] if abs(x["lat"] - story.GPS["jebel_ali"][0]) < 0.01
             and abs(x["lon"] - story.GPS["jebel_ali"][1]) < 0.01]
    assert jebel and all(x["place"]["name"] == "Jabal Ali" and x["place"]["country_code"] == "AE" for x in jebel)
    assert all(math.isclose(x["place"]["distance_km"], 6.4, abs_tol=0.3) for x in jebel)
    assert all(x["maps_url"].startswith("https://www.openstreetmap.org/?mlat=") for x in res["items"])
