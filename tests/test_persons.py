"""Person profiles / entity resolution (analyser/features/persons*.py) and co-location (colocation.py) on a synthetic
case: identifier normalisation, explainable suggestions (no auto-merge, names never merge, shared-number guard),
accept / reject / merge / split / undo with audit, person_items + the Analyse person filter, profile sections,
co-location meetings (forwarded-picture exclusion, Wi-Fi), 'who was near' and Word / PDF / Excel exports.
All data is synthetic."""
from __future__ import annotations

import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import persons_graph as G

T0 = 1717200000.0   # 2024-06-01T00:00:00Z
SAM = "+919876543210"


@pytest.fixture()
def pcase(tmp_path):
    ws = tmp_path / "ws"
    case = Case.create(str(ws), "Persons Test", examiner="DC Test")
    db = case.db
    now = time.time()
    for name in ("Ravi Mehta", "Sam Okoro"):
        db.execute("INSERT INTO custodians(name) VALUES (?)", (name,))
    cust = {r[1]: r[0] for r in db.execute("SELECT id, name FROM custodians")}
    for ev, label, c in ((1, "Ravi phone", "Ravi Mehta"), (2, "Sam phone", "Sam Okoro")):
        db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status) VALUES (?,?,?,?,?, 'done')",
                   (ev, label, f"/x{ev}", cust[c], now))

    def item(iid, ev, name, sha=None, cat="Database"):
        db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, category, sha256, custodian_id) "
                   "VALUES (?,?,?,?,?,?,?,?)", (iid, ev, f"ev{ev}:/{name}", name.rsplit("/", 1)[-1],
                                                name.rsplit(".", 1)[-1], cat, sha, ev))
    aid = [100]

    def art(iid, typ, ts, data, loc="x", title="t"):
        aid[0] += 1
        db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES (?,?,?,?,?,?,?,?)",
                   (aid[0], iid, typ, "x", ts, title, json.dumps(data), loc))
        return aid[0]

    item(1, 1, "data/contacts2.db")
    item(2, 1, "data/msgstore.db")
    item(3, 1, "data/wa.db")
    item(4, 2, "data/contacts2.db")
    item(5, 1, "data/accounts.db")
    item(6, 1, "DCIM/IMG_1.jpg", "a" * 64, "Image")
    item(7, 2, "DCIM/IMG_9.jpg", "b" * 64, "Image")
    item(8, 1, "DCIM/fwd.jpg", "c" * 64, "Image")
    item(9, 2, "WhatsApp/Media/fwd.jpg", "c" * 64, "Image")
    item(10, 1, "mail/a.eml", "d" * 64, "Email")
    item(11, 1, "data/WifiConfigStore.xml")
    item(12, 2, "data/WifiConfigStore.xml")
    item(13, 1, "data/mmssms.db")
    # contact cards on Ravi's phone: Sam with phone + gmail; Sam on WhatsApp
    art(1, "contact", None, {"name": "Sam O", "phones": ["98765 43210"], "emails": ["Sam.Okoro+work@googlemail.com"],
                             "app": "Contacts"}, title="Sam O")
    art(3, "contact", None, {"name": "Sam", "jid": "919876543210@s.whatsapp.net", "phones": [SAM], "app": "WhatsApp"},
        title="Sam · WhatsApp")
    # office landline saved under many unrelated names (shared-number guard)
    for k, nm in enumerate(("Office", "Anil Kumar", "Priya Shah", "Reception Desk", "Zubair Khan")):
        art(1, "contact", None, {"name": nm, "phones": ["+912226000000", f"+91900000000{k}"]}, title=nm)
    # Sam's own card on Sam's phone -> device 2; Ravi's Google account on Ravi's phone -> device 1
    art(4, "contact", None, {"name": "Me", "phones": [SAM], "is_owner_card": True}, title="Me · my card")
    art(5, "phone.account", None, {"username": "ravi.mehta@gmail.com", "account_type": "com.google",
                                   "service": "Google"}, title="ravi.mehta@gmail.com")
    # a name-only lookalike: different number, same name spelling-variant
    art(1, "contact", None, {"name": "Saam Okoro", "phones": ["+447700900123"], "emails": ["s.okoro@example.co.uk"]},
        title="Saam Okoro")
    # communications
    for k in range(4):
        db.execute("INSERT INTO comms(item_id, artifact_id, channel, sender, recipient, ts) VALUES (2, NULL, 'chat', ?, ?, ?)",
                   ("(device owner)", SAM, T0 + k * 60) if k % 2 == 0 else (SAM, "(device owner)", T0 + k * 60))
    db.execute("INSERT INTO comms(item_id, artifact_id, channel, sender, recipient, ts) VALUES (10, NULL, 'email', ?, ?, ?)",
               ("samokoro@gmail.com", "ravi.mehta@gmail.com", T0 + 300))
    db.execute("INSERT INTO emails(item_id, subject, from_addr, from_name, to_addrs, sent_at) VALUES (10,?,?,?,?,?)",
               ("Container manifest", "samokoro@gmail.com", "Sam Okoro", json.dumps(["ravi.mehta@gmail.com"]), T0 + 300))
    db.execute("INSERT INTO entities(id, type, value, display) VALUES (1, 'phone', ?, ?)", (SAM, SAM))
    db.execute("INSERT INTO entity_hits(entity_id, item_id, count) VALUES (1, 13, 2)")
    # money: Ravi pays Sam's mobile-number UPI ID
    art(13, "finance.transaction", T0 + 900, {"direction": "debit", "amount": 500.0, "counterparty_vpa": "9876543210@ybl",
                                              "counterparty_name": "SAM OKORO", "upi_ref": "411111111111"})
    # locations: Ravi (picture) and Sam (picture) ~60 m and 10 min apart in Mumbai; a forwarded picture on both phones
    art(6, "media.gps", T0 + 1000, {"lat": 19.0760, "lon": 72.8777}, "exif:gps")
    art(7, "media.gps", T0 + 1600, {"lat": 19.0765, "lon": 72.8780}, "exif:gps")
    art(8, "media.gps", T0 + 50000, {"lat": 28.6139, "lon": 77.2090}, "exif:gps")
    art(9, "media.gps", T0 + 50000, {"lat": 28.6139, "lon": 77.2090}, "exif:gps")
    # Wi-Fi: both phones joined the same access point within 20 minutes
    art(11, "phone.wifi", T0 + 90000, {"ssid": "CafeNet", "bssid": "AA:BB:CC:00:11:22"})
    art(12, "phone.wifi", T0 + 90000 + 1200, {"ssid": "CafeNet", "bssid": "aa-bb-cc-00-11-22"})
    db.commit()
    case.close()
    app = create_app(str(ws))
    with TestClient(app) as cl:
        cid = cl.get("/api/cases").json()[0]["id"]
        yield cl, cid, str(ws)


def _case_path(ws):
    return next(os.path.join(ws, d) for d in os.listdir(ws) if os.path.exists(os.path.join(ws, d, "case.db")))


# ------------------------------------------------------------------ normalisation
def test_normalisers():
    for raw in ("9876543210", "09876543210", "+91 98765 43210", "919876543210", "+91-98765-43210", "0091 98765 43210"):
        assert G.norm_phone(raw) == SAM, raw
    assert G.norm_phone("12345") is None
    assert G.norm_email("Sam.Okoro+work@GoogleMail.com") == "samokoro@gmail.com"
    assert G.norm_email("Sam.Okoro@example.com") == "sam.okoro@example.com"
    assert G.norm_value("whatsapp", "919876543210@s.whatsapp.net")[0] == "919876543210"
    assert G.norm_value("upi", "Ravi@OkHDFC")[0] == "ravi@okhdfc"
    assert G.norm_value("upi", "ravi@gmail.com") is None          # e-mail, not a UPI handle
    assert G.norm_value("imei", "35-693803-564380-9")[0] == "35693803564380"
    assert G.classify("919876543210@s.whatsapp.net")[0] == "whatsapp"
    assert G.classify("Ravi Mehta") is None
    # spelling / script tolerant name keys
    assert G.name_key("Mohammed Shaikh") == G.name_key("Muhammad Sheikh")
    assert G.name_key("राजेश कुमार") == G.name_key("Rajesh Kumar")
    assert G.name_key("Mr. Ravi Mehta") == G.name_key("mehta ravi")


# ------------------------------------------------------------------ suggestions
def test_suggestions_are_explainable_and_guarded(pcase):
    cl, cid, _ = pcase
    r = cl.get(f"/api/cases/{cid}/persons/suggestions").json()
    assert r["params"]["min_conf"] == G.DEFAULT_MIN_CONF and "investigative aid" in r["label"]
    sam = next(s for s in r["items"] if any(i["key"] == f"phone:{SAM}" for i in s["identifiers"]))
    keys = {i["key"] for i in sam["identifiers"]}
    assert {f"phone:{SAM}", "email:samokoro@gmail.com", "whatsapp:919876543210", "device:2",
            "upi:9876543210@ybl"} <= keys
    assert sam["type"] == "new" and sam["proposed_name"]
    assert any("WhatsApp JID contains the phone number" in e for e in sam["explain"])
    assert any("contact card" in e for e in sam["explain"])
    assert 0.6 <= sam["confidence"] < 1
    # the office landline is shared: it never glues unrelated contacts together
    office = [s for s in r["items"] if any(i["key"] == "phone:+912226000000" for i in s["identifiers"])]
    assert not office
    # Saam Okoro (different number and e-mail) is not in Sam's suggestion: names never link identifiers
    assert "phone:+447700900123" not in keys
    # Ravi's Google account -> Ravi's phone
    rv = next(s for s in r["items"] if any(i["key"] == "email:ravimehta@gmail.com" for i in s["identifiers"]))
    assert "device:1" in {i["key"] for i in rv["identifiers"]}


def test_accept_reject_merge_split_undo_audited(pcase):
    cl, cid, ws = pcase
    sug = cl.get(f"/api/cases/{cid}/persons/suggestions").json()["items"]
    sam_s = next(s for s in sug if any(i["key"] == f"phone:{SAM}" for i in s["identifiers"]))
    rv_s = next(s for s in sug if any(i["key"] == "email:ravimehta@gmail.com" for i in s["identifiers"]))
    # reject -> hidden; undo the rejection -> back
    rj = cl.post(f"/api/cases/{cid}/persons/suggestions/reject", json={"sig": rv_s["sig"], "title": rv_s["title"]}).json()
    assert rv_s["sig"] not in {s["sig"] for s in cl.get(f"/api/cases/{cid}/persons/suggestions").json()["items"]}
    assert cl.post(f"/api/cases/{cid}/persons/decisions/{rj['decision']}/undo").status_code == 200
    assert rv_s["sig"] in {s["sig"] for s in cl.get(f"/api/cases/{cid}/persons/suggestions").json()["items"]}
    # accept Sam
    a = cl.post(f"/api/cases/{cid}/persons/suggestions/accept", json={"sig": sam_s["sig"], "name": "Sam Okoro"})
    assert a.status_code == 200, a.text
    sam = a.json()["person"]
    assert sam["name"] == "Sam Okoro" and len(sam["identifiers"]) == len(sam_s["identifiers"])
    ph = next(i for i in sam["identifiers"] if i["kind"] == "phone")
    assert ph["source"] == "suggestion" and ph["basis"]["links"]
    # accepting again fails (resolved); attaching Sam's phone to another person needs move
    assert cl.post(f"/api/cases/{cid}/persons/suggestions/accept", json={"sig": sam_s["sig"]}).status_code == 409
    other = cl.post(f"/api/cases/{cid}/persons", json={"name": "Duplicate Sam",
                                                        "identifiers": [{"kind": "phone", "value": "09876543210"}]})
    assert other.status_code == 409 and "already belongs" in other.json()["detail"]
    dup = cl.post(f"/api/cases/{cid}/persons", json={"name": "Saam Okoro",
                                                      "identifiers": [{"kind": "phone", "value": "+447700900123"}]}).json()
    # name-only hint is weak and cannot be accepted
    nm = [s for s in cl.get(f"/api/cases/{cid}/persons/suggestions?type=name").json()["items"]]
    assert nm and nm[0]["strength"] == "weak" and "Names alone" in nm[0]["explain"][0]
    assert cl.post(f"/api/cases/{cid}/persons/suggestions/accept", json={"sig": nm[0]["sig"]}).status_code == 409
    # explicit merge, then undo
    m = cl.post(f"/api/cases/{cid}/persons/{sam['id']}/merge", json={"person_ids": [dup["id"]]})
    assert m.status_code == 200 and any(i["value"] == "+447700900123" for i in m.json()["identifiers"])
    assert cl.get(f"/api/cases/{cid}/persons/{dup['id']}").json()["status"] == "merged"
    decs = cl.get(f"/api/cases/{cid}/persons/decisions").json()["items"]
    merge_d = next(d for d in decs if d["action"] == "merge")
    # split something off after the merge -> undoing the merge is blocked until the split is undone
    uk = next(i for i in m.json()["identifiers"] if i["value"] == "+447700900123")
    sp = cl.post(f"/api/cases/{cid}/persons/{sam['id']}/split", json={"identifier_ids": [uk["id"]], "name": "UK number"})
    assert sp.status_code == 200
    assert cl.post(f"/api/cases/{cid}/persons/decisions/{merge_d['id']}/undo").status_code == 409
    split_d = cl.get(f"/api/cases/{cid}/persons/decisions").json()["items"][0]
    assert split_d["action"] == "split"
    assert cl.post(f"/api/cases/{cid}/persons/decisions/{split_d['id']}/undo").status_code == 200
    assert cl.post(f"/api/cases/{cid}/persons/decisions/{merge_d['id']}/undo").status_code == 200
    assert cl.get(f"/api/cases/{cid}/persons/{dup['id']}").json()["status"] == "active"
    assert not any(i["value"] == "+447700900123" for i in cl.get(f"/api/cases/{cid}/persons/{sam['id']}").json()["identifiers"])
    # every decision is in the audit trail
    c = Case(_case_path(ws), readonly=True)
    try:
        acts = {r[0] for r in c.db.execute("SELECT action FROM audit")}
    finally:
        c.close()
    assert {"persons.create", "persons.reject", "persons.undo", "persons.merge", "persons.split"} <= acts


def _mk_people(cl, cid):
    sug = cl.get(f"/api/cases/{cid}/persons/suggestions").json()["items"]
    sam_s = next(s for s in sug if any(i["key"] == f"phone:{SAM}" for i in s["identifiers"]))
    sam = cl.post(f"/api/cases/{cid}/persons/suggestions/accept", json={"sig": sam_s["sig"], "name": "Sam Okoro"}).json()["person"]
    ravi = cl.post(f"/api/cases/{cid}/persons", json={"name": "Ravi Mehta", "identifiers": [
        {"kind": "device", "value": "1"}, {"kind": "email", "value": "ravi.mehta@gmail.com"}]}).json()
    return sam, ravi


def test_profile_sections_and_search_filter(pcase):
    cl, cid, _ = pcase
    sam, ravi = _mk_people(cl, cid)
    p = cl.get(f"/api/cases/{cid}/persons/{sam['id']}/profile").json()
    assert p["comms"]["total"] == 5
    assert {c["channel"] for c in p["comms"]["channels"]} == {"chat", "email"}
    top = p["comms"]["counterparts"][0]
    assert top["party"] == "(device owner)" or top.get("person_id") == ravi["id"]
    assert p["emails"][0]["subject"] == "Container manifest"
    assert p["money"]["totals"]["counterparty"]["debit"] == 500.0
    assert any(a["name"] == "Sam Okoro" for a in p["aliases"])
    assert p["locations"]["total"] >= 1 and p["locations"]["by_attribution"].get("picture")
    assert p["devices"][0]["evidence_id"] == 2
    assert p["items"] >= 2
    pr = cl.get(f"/api/cases/{cid}/persons/{ravi['id']}/profile").json()
    assert pr["comms"]["total"] == 5 and pr["money"]["totals"]["own"]["count"] == 1
    tl = cl.get(f"/api/cases/{cid}/persons/{sam['id']}/timeline").json()
    assert tl["total"] >= 6 and {e["kind"] for e in tl["items"]} >= {"chat", "money", "location"}
    cm = cl.get(f"/api/cases/{cid}/persons/{sam['id']}/comms", params={"channel": "chat"}).json()
    assert cm["total"] == 4 and {x["direction"] for x in cm["items"]} == {"in", "out"}
    # Analyse filter: items reached by Sam's identifiers
    r = cl.post(f"/api/cases/{cid}/search", json={"q": "", "filters": {"person": [sam["id"]]}, "page_size": 100})
    assert r.status_code == 200, r.text
    ids = {x["id"] for x in r.json()["items"]}
    assert {2, 10, 13} <= ids and 6 not in ids
    # lookup box
    lk = cl.get(f"/api/cases/{cid}/persons/lookup", params={"q": "98765"}).json()
    assert any(m["key"] == f"phone:{SAM}" and m.get("person_id") == sam["id"] for m in lk["matches"])
    lst = cl.get(f"/api/cases/{cid}/persons", params={"q": "okoro"}).json()
    assert [x["id"] for x in lst["items"]] == [sam["id"]]


def test_colocation_and_near(pcase):
    cl, cid, _ = pcase
    sam, ravi = _mk_people(cl, cid)
    r = cl.get(f"/api/cases/{cid}/colocation", params={"a": f"person:{ravi['id']}", "b": f"person:{sam['id']}",
                                                         "distance_m": 100, "window_min": 30})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["params"]["distance_m"] == 100 and res["params"]["window_min"] == 30
    gps = [m for m in res["meetings"] if "gps" in m["kinds"]]
    wifi = [m for m in res["meetings"] if "wifi" in m["kinds"]]
    assert len(gps) == 1 and gps[0]["min_distance_m"] < 100 and gps[0]["place"]["name"]
    assert gps[0]["evidence"][0]["a"]["attribution"] == "picture"
    assert len(wifi) == 1 and wifi[0]["network"] == "aa:bb:cc:00:11:22"
    assert res["excluded"]["same_file"] == 1                       # the forwarded picture is not a meeting
    assert any("Investigative aid" in n for n in res["notes"])
    assert any("cell" in n for n in res["notes"])                    # no cell records: said so
    # tighter window: no GPS meeting
    r2 = cl.get(f"/api/cases/{cid}/colocation", params={"a": "evidence:1", "b": "evidence:2", "distance_m": 100,
                                                          "window_min": 5, "kinds": "gps"}).json()
    assert not r2["meetings"]
    near = cl.get(f"/api/cases/{cid}/colocation/near", params={"lat": 19.0762, "lon": 72.8778, "radius_m": 150}).json()
    labels = {s["label"] for s in near["subjects"]}
    assert labels == {"Ravi Mehta", "Sam Okoro"}
    subj = cl.get(f"/api/cases/{cid}/colocation/subjects").json()
    assert len(subj["persons"]) == 2 and len(subj["devices"]) == 2
    assert cl.get(f"/api/cases/{cid}/colocation", params={"a": "bogus", "b": "evidence:1"}).status_code == 400


@pytest.mark.parametrize("fmt", ["docx", "pdf", "xlsx"])
def test_exports(pcase, fmt):
    cl, cid, ws = pcase
    sam, ravi = _mk_people(cl, cid)
    r = cl.post(f"/api/cases/{cid}/persons/{sam['id']}/export", json={"format": fmt, "timezone": "Asia/Kolkata"})
    assert r.status_code == 200, r.text
    e = r.json()
    assert e["file"].endswith("." + fmt) and len(e["sha256"]) == 64 and e["bytes"] > 1000
    r2 = cl.post(f"/api/cases/{cid}/colocation/export", json={"format": fmt, "a": f"person:{ravi['id']}",
                                                               "b": f"person:{sam['id']}", "distance_m": 100,
                                                               "window_min": 30})
    assert r2.status_code == 200, r2.text
    r3 = cl.post(f"/api/cases/{cid}/colocation/export", json={"format": fmt, "mode": "near", "lat": 19.0762,
                                                               "lon": 72.8778, "radius_m": 150})
    assert r3.status_code == 200, r3.text
