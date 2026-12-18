"""Google Takeout parser suite (analyser/extract/parsers/takeout) + feature API (analyser/features/takeout.py).
All fixtures are synthetic (tests/fixtures/takeout/build_takeout.py)."""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import subprocess
import sys
import tracemalloc

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.extract import AnalyseOptions, analyse, sniff
from analyser.extract.parsers.takeout import _common as C
from analyser.extract.parsers.takeout import autofill as AF
from analyser.extract.parsers.takeout import detect, location

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests", "fixtures", "takeout"))
import build_takeout as B  # noqa: E402


def _an(path: str, name: str | None = None):
    data = open(path, "rb").read()

    def op():
        return io.BytesIO(data)
    name = name or os.path.basename(path)
    return analyse(op, name, len(data), sniff(data[:65536], name, op), AnalyseOptions())


def _types(a) -> dict:
    out: dict = {}
    for x in a.artifacts:
        out[x["type"]] = out.get(x["type"], 0) + 1
    return out


@pytest.fixture(scope="module")
def tk(tmp_path_factory):
    root = tmp_path_factory.mktemp("takeout_src")
    facts = B.build(str(root))
    return str(root / "Takeout"), facts


# ------------------------------------------------------------------ timestamps
def U(*a):
    return dt.datetime(*a, tzinfo=dt.timezone.utc).timestamp()


def test_timestamp_formats():
    t = U(2026, 4, 8, 10, 15)
    assert C.webkit_ts(B.wk(dt.datetime(2026, 4, 8, 10, 15, tzinfo=dt.timezone.utc))) == pytest.approx(t)
    assert C.num_ts(int(t * 1000)) == pytest.approx(t)            # ms
    assert C.num_ts(int(t * 1_000_000)) == pytest.approx(t)       # Unix µs
    assert C.num_ts(B.wk(dt.datetime(2026, 4, 8, 10, 15, tzinfo=dt.timezone.utc))) == pytest.approx(t)  # WebKit µs
    assert C.parse_ts("2026-04-08T10:15:00Z") == (t, "utc")
    assert C.parse_ts("2026-04-08T15:45:00.000+05:30")[0] == pytest.approx(t)
    assert C.parse_ts(str(int(t * 1000)))[0] == pytest.approx(t)
    assert C.parse_ts("8 Apr 2026, 15:45:00 IST") == (pytest.approx(t), "zone IST")
    assert C.parse_ts("Apr 8, 2026, 3:45:00 PM IST")[0] == pytest.approx(t)
    assert C.parse_ts("Wednesday, 8 April 2026 at 10:15:00 UTC") == (pytest.approx(t), "utc")
    assert C.parse_ts("8 अप्रैल 2026, 15:45:00 IST")[0] == pytest.approx(t)       # Hindi month name
    assert C.parse_ts({"timestamp": str(int(t)), "formatted": "x"})[0] == pytest.approx(t)
    assert C.parse_date_text("Wednesday, 8 Apr 2026") == dt.date(2026, 4, 8)
    assert C.parse_date_text("08/04/2026") == dt.date(2026, 4, 8)                  # day first (India)
    assert C.latlng({"latitudeE7": 286139000, "longitudeE7": 772090000}) == (28.6139, 77.209)
    assert C.latlng("28.6139°, 77.2090°") == (28.6139, 77.209)
    assert C.latlng("geo:28.6139,77.209") == (28.6139, 77.209)
    assert C.latlng({"latitudeE7": 0, "longitudeE7": 0}) is None


def test_streaming_json_chunk_boundaries():
    doc = {"locations": [{"a": i, "s": "x]}[{,\"" * (i % 5), "n": [1, {"b": None}]} for i in range(300)],
           "meta": {"k": "v"}, "n": 12345678901234}
    raw = json.dumps(doc).encode("utf-8")
    for chunk in (1, 7, 64, 1 << 20):
        got = list(C.iter_json(io.BytesIO(b"\xef\xbb\xbf" + raw), chunk=chunk))
        els = [v for k, v, el in got if el]
        assert els == doc["locations"]
        assert ("meta", {"k": "v"}, False) in got and ("n", 12345678901234, False) in got
    arr = json.dumps([{"x": "é"}, 2, "three"]).encode("utf-8")
    assert [v for _, v, _ in C.iter_json(io.BytesIO(arr), chunk=3)] == [{"x": "é"}, 2, "three"]


# ------------------------------------------------------------------ detection (structure, not names)
def test_detect_by_structure_not_localised_names(tk):
    root, _ = tk
    p = os.path.join(root, "मेरी गतिविधि", "खोज", "MyActivity.json")
    head = open(p, "rb").read(65536)
    assert detect("मेरी गतिविधि.json", head, "json") == "activity_json"      # renamed / localised file
    assert detect("x.json", json.dumps(B.records_doc()).encode(), "json") == "records"
    assert detect("x.json", json.dumps(B.semantic_doc()).encode(), "json") == "semantic"
    assert detect("x.json", json.dumps(B.timeline_doc()).encode(), "json") == "timeline"
    assert detect("x.json", json.dumps(B.timeline_ios()).encode(), "json") == "timeline_ios"
    assert detect("anything.json", json.dumps(B.autofill_doc()).encode(), "json") == "chrome_autofill"
    assert detect("x.html", B.activity_html().encode(), "html") == "activity_html"
    assert detect("plain.json", b'{"a": 1}', "json") is None
    assert detect("notes.html", b"<html><body>hello</body></html>", "html") is None


# ------------------------------------------------------------------ Chrome autofill + journeys
def test_autofill_classes_and_journeys(tk):
    root, facts = tk
    a = _an(os.path.join(root, "Chrome", "Addresses and more.json"))
    assert a.meta["google_takeout"] == "chrome_autofill"
    t = _types(a)
    assert t["chrome.autofill"] == 25 and t["travel.journey"] == 2 and t["chrome.autofill.profile"] == 2
    assert t["chrome.autofill.use"] == 3              # second usages are timeline-visible
    by = {(x["data"]["field"], x["data"]["value"]): x["data"] for x in a.artifacts if x["type"] == "chrome.autofill"}
    P = facts["person"]
    assert by[("email", P["email"])]["class"] == "contact"
    assert by[("loginfmt", P["alt_email"])]["class"] == "account"
    assert by[("mobile-number", P["phone"])]["subtype"] == "phone"
    assert by[("upiVpa", P["upi"])]["subtype"] == "upi"
    assert by[("_gstname", P["gstin"])]["class"] == "payment" and by[("_gstname", P["gstin"])]["subtype"] == "gstin"
    assert by[("firstName", "Arjun")]["class"] == "identity"
    assert by[("txtDOB", "12/07/1990")]["subtype"] == "date_of_birth"
    assert by[("trackInput", "EZ123456789IN")]["class"] == "parcel"
    assert by[("_subject", "Invoice query for order 7781")]["class"] == "email_subject"
    assert by[("q", "cheap hotels near firozpur")]["class"] == "search"
    assert by[("security_answer", "blue lotus")]["class"] == "credential_hint"
    e = by[("email", P["email"])]
    assert e["first_used"] == "2025-10-01T07:00:00Z" and e["last_used"] == "2026-04-01T12:00:00Z"
    assert e["use_count"] == 2 and e["basis"]
    js = sorted((x for x in a.artifacts if x["type"] == "travel.journey"), key=lambda x: x["ts"])
    j1, j2 = js[0]["data"], js[1]["data"]
    assert (j1["from"], j1["to"], j1["travel_date"], j1["mode"]) == ("NDLS, New Delhi", "FZR, Firozpur Cantt",
                                                                     "2026-04-08", "train")
    assert j1["refs"]["pnr"] == ["4521873690"] and j1["refs"]["train"] == ["14625"]
    assert j1["booked_at"] == "2026-03-20T10:00:05Z" and j1["travellers"].startswith("1 Adult")
    assert (j2["from_code"], j2["to_code"], j2["travel_date"], j2["mode"]) == ("DEL", "BOM", "2026-04-17", "flight")
    assert j2["refs"]["pnr"] == ["QX7P2M"] and js[0]["data"]["derived"] is True
    card = next(x for x in a.artifacts if x["type"] == "chrome.autofill.profile" and x["data"]["kind"] == "card")
    assert card["data"]["card"] == "•••• 1111" and "4111111111111111" not in json.dumps(card)


def test_journey_clustering_rules():
    T0 = U(2026, 1, 1, 10)
    ev = [  # two sessions (> 15 min apart); the second searches two routes
        {"ts": T0, "role": "from", "value": "NDLS, New Delhi", "field": "fromCity", "index": 0},
        {"ts": T0 + 60, "role": "to", "value": "LKO, Lucknow", "field": "toCity", "index": 1},
        {"ts": T0 + 120, "role": "date", "value": "Mon, 5 Jan 2026", "field": "departure", "index": 2},
        {"ts": T0 + 3600, "role": "from", "value": "DEL, Delhi", "field": "fromCity", "index": 3},
        {"ts": T0 + 3660, "role": "to", "value": "GOI, Goa", "field": "toCity", "index": 4},
        {"ts": T0 + 3700, "role": "to", "value": "BLR, Bengaluru", "field": "toCity", "index": 5},
        {"ts": T0 + 3720, "role": "pnr", "value": "AB12CD", "field": "pnr", "index": 6},
    ]
    js = AF.reconstruct_journeys(ev)
    assert [(j["from"], j["to"]) for j in js] == [("NDLS, New Delhi", "LKO, Lucknow"), ("DEL, Delhi", "GOI, Goa"),
                                                  ("DEL, Delhi", "BLR, Bengaluru")]
    assert js[0]["travel_date"] == "2026-01-05" and js[0]["mode"] == "train"       # NDLS/LKO station codes
    assert js[1]["mode"] == "flight" and js[2]["refs"]["pnr"] == ["AB12CD"]
    assert AF.reconstruct_journeys(ev, window=30) != js                            # window matters
    assert AF.classify("toCity", "Mumbai")["class"] == "travel"
    assert AF.classify("city", "Pune")["class"] == "address"
    assert AF.classify("search-bar-input", "x")["class"] == "search"


# ------------------------------------------------------------------ My Activity
def test_my_activity_json_and_html(tk):
    root, _ = tk
    a = _an(os.path.join(root, "मेरी गतिविधि", "खोज", "MyActivity.json"))
    assert _types(a) == {"web.search": 1, "activity.event": 3, "payment.transaction": 1}
    s = next(x for x in a.artifacts if x["type"] == "web.search")
    assert s["data"]["query"] == "train ticket new delhi to firozpur" and s["data"]["lat"] == pytest.approx(28.6139)
    pay = next(x for x in a.artifacts if x["type"] == "payment.transaction")
    assert (pay["data"]["amount"], pay["data"]["currency"], pay["data"]["counterparty"]) == ("1250.00", "INR",
                                                                                           "Lotus Travels")
    h = _an(os.path.join(root, "मेरी गतिविधि", "YouTube", "MyActivity.html"))
    assert _types(h) == {"activity.event": 1, "web.search": 1}
    w = next(x for x in h.artifacts if x["type"] == "activity.event")
    assert w["data"]["action"] == "watched" and w["data"]["subtitles"] == ["Demo News"]
    assert w["ts"] == pytest.approx(U(2026, 4, 8, 14, 0, 12))                     # 19:30:12 IST
    q = next(x for x in h.artifacts if x["type"] == "web.search")
    assert q["data"]["query"] == "ferozepur hotels" and q["ts"] == pytest.approx(U(2026, 4, 7, 15, 45))
    assert q["data"]["lat"] == pytest.approx(30.925)


def test_my_activity_large_stream(tmp_path):
    p = tmp_path / "MyActivity.json"
    with open(p, "w", encoding="utf-8") as f:
        f.write("[")
        for i in range(120_000):
            f.write(("," if i else "") + json.dumps({"header": "YouTube", "title": f"Watched video {i}",
                                                     "time": "2026-01-01T00:00:00Z", "products": ["YouTube"]}))
        f.write("]")
    from analyser.extract.parsers.takeout import activity
    with open(p, "rb") as f:
        r = activity.parse_json_stream(f, 100_000)
    assert r["meta"]["activity_entries"] == 120_000 and len(r["artifacts"]) == 100_000
    assert r["meta"]["artifacts_capped"] == {"stored": 100_000, "total": 120_000}


# ------------------------------------------------------------------ Location History: all formats
def test_location_formats(tk):
    root, _ = tk
    rec = _an(os.path.join(root, "स्थान इतिहास (टाइमलाइन)", "Records.json"))
    pts = [x for x in rec.artifacts if x["type"] == "location.point"]
    assert rec.meta["raw_fixes"] == 5 and len(pts) == 4                  # one stationary repeat summarised
    assert pts[0]["ts"] == pytest.approx(U(2026, 4, 8, 3))                # ISO timestamp (new format)
    assert pts[1]["data"]["activity"] == "IN_RAIL_VEHICLE"
    assert pts[2]["ts"] == pytest.approx(U(2026, 4, 8, 6))                # timestampMs (old format)
    sem = _an(os.path.join(root, "स्थान इतिहास (टाइमलाइन)", "Semantic Location History", "2026", "2026_अप्रैल.json"))
    v = next(x for x in sem.artifacts if x["type"] == "location.visit")["data"]
    assert v["name"] == "Firozpur Cantt Railway Station" and v["duration_min"] == 45.0
    tr = next(x for x in sem.artifacts if x["type"] == "location.trip")["data"]
    assert tr["mode"] == "IN_TRAIN" and tr["distance_m"] == 382000
    tl = _an(os.path.join(root, "Location History (Timeline)", "Timeline.json"))
    t = _types(tl)
    assert t["location.visit"] == 2 and t["location.trip"] == 1 and t["location.point"] >= 2
    vis = next(x for x in tl.artifacts if x["type"] == "location.visit" and x["data"].get("place_id") == "ChIJdemo2")
    assert vis["ts"] == pytest.approx(U(2026, 4, 9, 4, 30)) and vis["data"]["lat"] == pytest.approx(30.9331)
    assert any(x["data"].get("kind") == "frequent_place" for x in tl.artifacts)
    ios = _an(os.path.join(root, "location-history.json"))
    assert _types(ios) == {"location.visit": 1, "location.trip": 1}
    trip = next(x for x in ios.artifacts if x["type"] == "location.trip")["data"]
    assert trip["end_lat"] == pytest.approx(28.643) and trip["distance_m"] == 381000


def test_records_50mb_streams_within_memory(tmp_path):
    p = tmp_path / "Records.json"
    n = B.big_records(str(p), 50)
    assert os.path.getsize(p) >= 50 * 1024 * 1024
    tracemalloc.start()
    try:
        with open(p, "rb") as f:
            r = location.parse_stream(f, "records", 200_000, cap=20_000)
        _cur, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert r["meta"]["raw_fixes"] == n
    assert peak < 60 * 1024 * 1024, peak                                   # json.load would need several x 50 MB
    pts = [x for x in r["artifacts"] if x["type"] == "location.point"]
    assert 10_000 <= len(pts) < 20_000
    ts = [x["ts"] for x in pts]
    assert ts == sorted(ts) and r["meta"]["first_fix"] < "2020-01-02" and r["meta"]["last_fix"] > "2022"
    assert pts[-1]["ts"] > U(2022, 1, 1)                                   # decimation keeps the whole span


# ------------------------------------------------------------------ other products
def test_other_products(tk):
    root, _ = tk
    cases = {
        ("Chrome", "History.json"): {"web.visit": 2},
        ("Chrome", "Bookmarks.html"): {"web.bookmark": 2},
        ("Chrome", "Extensions.json"): {"chrome.extension": 1},
        ("Chrome", "Device Information.json"): {"account.device": 1},
        ("Google Pay", "Google transactions", "transactions_123456.csv"): {"payment.transaction": 1},
        ("Access Log Activity", "Activities - A list of Google services accessed by your devices.csv"): {"account.login": 2},
        ("Keep", "Trip checklist.json"): {"note": 1},
        ("Maps (your places)", "Saved Places.json"): {"maps.place": 1},
        ("YouTube and YouTube Music", "comments", "comments.csv"): {"youtube.comment": 1},
        ("YouTube and YouTube Music", "subscriptions", "subscriptions.csv"): {"youtube.subscription": 1},
        ("Google Photos", "Photos from 2026", "IMG_20260408_101500.jpg.supplemental-metadata.json"): {"photos.metadata": 1},
        ("Drive", "Plans", "route.txt-info.json"): {"drive.metadata": 1},
        ("Hangouts", "Hangouts.json"): {"chat.message": 2},
        ("Google Chat", "Groups", "DM abc", "messages.json"): {"chat.message": 2},
        ("Fit", "Daily activity metrics", "Daily activity metrics.csv"): {"fit.daily": 1},
        ("archive_browser.html",): {"takeout.archive": 1},
        ("Contacts", "All Contacts", "All Contacts.vcf"): {"contact": 1},
        (B.PERSON["email"] + ".ics",): None,
    }
    for parts, want in cases.items():
        p = os.path.join(root, *parts) if parts[0] != B.PERSON["email"] + ".ics" else \
            os.path.join(root, "Calendar", parts[0])
        a = _an(p)
        assert a.status is None, (parts, a.status, a.status_detail)
        assert _types(a) == (want or {"calendar.event": 1}), parts
    h = _an(os.path.join(root, "Hangouts", "Hangouts.json"))
    assert len(h.comms) == 2 and h.artifacts[1]["data"]["sender"] == "Arjun Verma"
    login = _an(os.path.join(root, "Access Log Activity",
                             "Activities - A list of Google services accessed by your devices.csv")).artifacts[0]["data"]
    assert login["ip"] == "198.51.100.23" and login["device"].startswith("Android 14")
    ph = _an(os.path.join(root, "Google Photos", "Photos from 2026",
                          "IMG_20260408_101500.jpg.supplemental-metadata.json")).artifacts[0]
    assert ph["data"]["photo"] == "IMG_20260408_101500.jpg" and ph["data"]["people"] == ["Ravi"]
    assert ph["ts"] == pytest.approx(U(2026, 4, 8, 4, 45))
    keep = _an(os.path.join(root, "Keep", "Trip checklist.json"))
    assert "platform 2" in keep.text and keep.artifacts[0]["data"]["labels"] == ["travel"]
    sub = _an(os.path.join(root, "Google Account", B.PERSON["email"] + ".SubscriberInfo.html")).artifacts[0]["data"]
    assert "203.0.113.45" in sub["ips"] and B.PERSON["alt_email"] in sub["emails"]


def test_plain_json_is_untouched(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"name": "x", "items": [1, 2, 3]}))
    a = _an(str(p))
    assert "google_takeout" not in a.meta and not a.artifacts and "items" in a.text


# ------------------------------------------------------------------ ingested case + API
@pytest.fixture(scope="module")
def tk_case(tk, tmp_path_factory):
    root, facts = tk
    ws = tmp_path_factory.mktemp("takeout_ws")

    def run(*args):
        r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True,
                           timeout=600)
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
        return r.stdout
    cid = run("create-case", "--workspace", str(ws), "--name", "Takeout Test").strip().splitlines()[-1]
    run("ingest", "--workspace", str(ws), "--case", cid, "--path", os.path.dirname(root), "--custodian",
        "Arjun Verma", "--no-ocr")
    return str(ws), cid, facts


def test_api_summary_profile_journeys(tk_case):
    ws, cid, facts = tk_case
    P = facts["person"]
    with TestClient(create_app(ws)) as cl:
        s = cl.get(f"/api/cases/{cid}/takeout/summary").json()
        ev = s["evidences"][0]
        assert ev["roots"][0]["name"] == "Takeout" and ev["roots"][0].get("index_item_id")
        assert P["email"] in ev["accounts"]
        names = {f["name"] for f in ev["folders"]}
        assert {"मेरी गतिविधि", "स्थान इतिहास (टाइमलाइन)", "Chrome"} <= names       # localised folders kept
        prods = {p["product"]: p for p in ev["products"]}
        assert {"Chrome", "Location History", "YouTube", "Google Pay", "Google Account", "Keep"} <= set(prods)
        assert prods["Chrome"]["by_type"]["travel.journey"] == 2 and prods["Chrome"]["first"]

        pr = cl.get(f"/api/cases/{cid}/takeout/profile").json()
        assert pr["derived"] is True and P["email"] in pr["accounts"]
        g = {x["kind"]: x["values"] for x in pr["groups"]}
        emails = {v["value"].lower(): v for v in g["email"]}
        assert P["email"] in emails and P["alt_email"] in emails
        em = emails[P["email"]]
        assert em["source_count"] >= 3 and em["first_seen"] <= "2025-10-01T07:00:00Z"
        assert all(s["artifact_id"] and s["item_id"] for s in em["sources"])
        phones = g["phone"]
        assert len([v for v in phones if v["value"].replace(" ", "").endswith("9810012345")]) == 1  # deduplicated
        assert any(v["value"] == P["upi"] for v in g["payment"])
        assert {"198.51.100.23", "203.0.113.45"} <= {v["value"] for v in g["ip"]}
        assert any("Pixel 7" in v["value"] for v in g["device"])
        assert any(v["value"] == P["username"] for v in g["username"])
        assert any(v["value"] == P["name"] for v in g["name"])

        js = cl.get(f"/api/cases/{cid}/takeout/journeys").json()
        assert js["derived"] and js["total"] == 2
        j = js["items"][0]
        assert j["data"]["to"] == "FZR, Firozpur Cantt"
        assert {x["field"] for x in j["sources"]} >= {"fromCity", "toCity", "departure", "pnr-booking-ref"}

        af = cl.get(f"/api/cases/{cid}/takeout/autofill", params={"cls": "travel"}).json()
        assert af["total"] == 11 and af["classes"]["payment"] == 2
        assert all(x["data"]["class"] == "travel" for x in af["items"])
        assert cl.get(f"/api/cases/{cid}/takeout/autofill", params={"q": "okaxis"}).json()["total"] == 1

        act = cl.get(f"/api/cases/{cid}/takeout/activity", params={"product": "YouTube"}).json()
        assert act["total"] == 4 and {a["value"] for a in act["actions"]} >= {"watched", "searched", "commented"}
        act2 = cl.get(f"/api/cases/{cid}/takeout/activity", params={"action": "payment"}).json()
        assert act2["total"] == 2

        pl = cl.get(f"/api/cases/{cid}/takeout/places", params={"kind": "visit"}).json()
        assert pl["counts"]["location.visit"] == 4 and pl["points"]["count"] >= 6
        assert all(x["type"] == "location.visit" for x in pl["items"])
        assert any((x.get("place") or {}).get("distance_km") is not None for x in pl["items"])

        acc = cl.get(f"/api/cases/{cid}/takeout/accounts").json()
        assert len(acc["logins"]) == 2 and len(acc["devices"]) == 1 and len(acc["info"]) == 1

        # one evidence filter
        assert cl.get(f"/api/cases/{cid}/takeout/journeys", params={"evidence_id": 99}).json()["total"] == 0


def test_sidecars_linked_and_photo_gps_on_locations(tk_case):
    ws, cid, _ = tk_case
    with TestClient(create_app(ws)) as cl:
        loc = cl.get(f"/api/cases/{cid}/locations").json()
        sc = [x for x in loc["items"] if (x.get("locator") or "").startswith("takeout:photos-sidecar")]
        assert len(sc) == 1 and sc[0]["lat"] == pytest.approx(30.925)
        items = cl.get(f"/api/cases/{cid}/artifacts", params={"type": "photos.metadata"}).json()["items"]
        links = cl.get(f"/api/cases/{cid}/takeout/links", params={"item_id": items[0]["item_id"]}).json()["items"]
        assert links and links[0]["target_name"] == "IMG_20260408_101500.jpg" and links[0]["gps_artifact_id"]
        dm = cl.get(f"/api/cases/{cid}/artifacts", params={"type": "drive.metadata"}).json()["items"][0]
        l2 = cl.get(f"/api/cases/{cid}/takeout/links", params={"item_id": dm["item_id"]}).json()["items"]
        assert l2[0]["target_name"] == "route.txt"


def test_chat_conversations_and_gmail_labels(tk_case):
    ws, cid, P = tk_case
    with TestClient(create_app(ws)) as cl:
        conv = cl.get(f"/api/cases/{cid}/conversations").json()
        assert conv["total"] >= 2
        apps = {x.get("platform") for x in conv["items"]}
        assert apps                                         # Google Chat + Hangouts appear in Conversations
        tl = cl.get(f"/api/cases/{cid}/timeline/events", params={"page_size": 1000}).json()
        assert any(e["title"].startswith("Journey (train)") for e in tl["items"])
        r = cl.post(f"/api/cases/{cid}/search", json={"q": "Ticket"}).json()
        em = [x for x in r.get("items", []) if x.get("category") == "Email"]
        assert em
        it = cl.get(f"/api/cases/{cid}/items/{em[0]['id']}").json()
        meta = json.dumps(it.get("meta") or it)
        assert "Travel" in meta and "X-Gmail-Labels" in meta


def test_locations_page_takeout_source(tk_case):
    ws, cid, _ = tk_case
    with TestClient(create_app(ws)) as cl:
        res = cl.get(f"/api/cases/{cid}/locations").json()
        assert res["sources"]["takeout"] == res["total"] > 0 and res["sources"]["other"] == 0
        tk = cl.get(f"/api/cases/{cid}/locations", params={"source": "takeout", "page_size": 1000}).json()["items"]
        kinds = {x.get("kind") for x in tk}
        assert {"visit", "trip", "point"} <= kinds
        v = next(x for x in tk if x.get("place_name") == "Firozpur Cantt Railway Station")
        assert v["duration_min"] == 45.0 and v["address"].startswith("Cantonment") and v["place"]["distance_km"] >= 0
        tr = next(x for x in tk if x.get("kind") == "trip" and x.get("mode") == "IN_TRAIN")
        assert tr["end_lat"] == pytest.approx(30.925) and tr["end_place"] and tr["distance_m"] == 382000
        assert any((x.get("locator") or "").startswith("takeout:photos-sidecar") for x in tk)
        assert cl.get(f"/api/cases/{cid}/locations", params={"evidence_id": 99}).json()["total"] == 0
        assert cl.get(f"/api/cases/{cid}/locations", params={"evidence_id": 1}).json()["total"] == res["total"]
        r = cl.get(f"/api/cases/{cid}/locations.csv", params={"source": "takeout"}, headers={"X-Examiner": "T"})
        import csv as _csv
        rows = list(_csv.DictReader(io.StringIO(r.content.decode("utf-8-sig"))))
        assert len(rows) == len(tk) and {"kind", "recorded_place_name", "end_latitude", "duration_min"} <= set(rows[0])
        assert any(x["recorded_place_name"] == "Firozpur Cantt Railway Station" for x in rows)
