"""Devices & apps page (analyser/features/devices.py) on a synthetic case: device cards (device.info, UFDR
phone.device, derived), per-app summary from mobile:* locators with recovered counts, installed apps, usage,
finance transactions + CSV, and the artifacts locator filter used by the "open artifacts" link."""
from __future__ import annotations

import csv
import io
import json
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case

T0 = 1717200000.0   # 2024-06-01T00:00:00Z


@pytest.fixture()
def dev_case(tmp_path):
    ws = tmp_path / "ws"
    case = Case.create(str(ws), "Devices Test", examiner="DC Test")
    db = case.db
    now = time.time()
    for ev, label in ((1, "Pixel FFS"), (2, "iPhone backup"), (3, "UFDR report"), (4, "Laptop")):
        db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (?,?,?,?, 'done')",
                   (ev, label, f"/x{ev}", now))
    items = {}

    def item(iid, ev, name):
        db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, category) VALUES (?,?,?,?,?,?)",
                   (iid, ev, f"ev{ev}:/{name}", name.rsplit("/", 1)[-1], "db", "Database"))
        items[name] = iid
    aid = [100]

    def art(iid, typ, ts, data, loc, title="t"):
        aid[0] += 1
        db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES (?,?,?,?,?,?,?,?)",
                   (aid[0], iid, typ, "x", ts, title, json.dumps(data), loc))
        return aid[0]

    item(1, 1, "data/data/com.whatsapp/databases/msgstore.db")
    item(2, 1, "data/system/packages.xml")
    item(3, 1, "data/system/usagestats/0/daily/1")
    item(4, 1, "data/data/com.android.providers.telephony/databases/mmssms.db")
    item(5, 1, "extraction.json")
    item(6, 2, "HomeDomain/Library/SMS/sms.db")
    item(7, 3, "report.xml")
    item(8, 4, "notes.txt")
    art(5, "device.info", T0 - 86400, {"make": "Google", "model": "Pixel 7", "os": "Android", "os_version": "14",
                                      "serial": "SER123", "imei": ["356938035643809"], "extraction_type": "Full file system",
                                      "tool": "ADB / tar", "container": "tar"}, "container:device", "Google Pixel 7")
    wa = "mobile:android:whatsapp:"
    for k in range(5):
        d = {"app": "WhatsApp", "platform": "android", "text": f"m{k}"}
        if k == 3:
            d["recovered"] = "wal"
        if k == 4:
            d.update(recovered=True, recovered_from="freelist")
        art(1, "chat.message", T0 + k * 60, d, f"{wa}table=message;rowid={k}")
    art(1, "contact", T0, {"app": "WhatsApp", "platform": "android", "name": "Asha"}, f"{wa}table=wa_contacts;rowid=1")
    for pkg, name in (("com.whatsapp", "WhatsApp"), ("com.phonepe.app", "PhonePe"), ("com.google.android.apps.nbu.paisa.user", None)):
        art(2, "app.installed", T0 - 30 * 86400, {"app": "packages", "platform": "android", "package": pkg,
                                                 "name": name, "version": "1.0"}, f"mobile:android:packages:pkg={pkg}")
    for k in range(4):
        art(3, "app.usage", T0 + k * 86400 / 2, {"app": "usagestats", "platform": "android", "package": "com.whatsapp",
                                                 "duration_ms": 60000}, f"mobile:android:usagestats:e={k}")
    art(3, "device.state", T0, {"app": "usagestats", "platform": "android", "state": "screen_on"}, "mobile:android:usagestats:s=1")
    sms = art(4, "chat.message", T0 + 5000, {"app": "SMS", "platform": "android", "sender": "VM-HDFCBK",
                                             "text": "Rs 500 debited"}, "mobile:android:sms:rowid=9")
    fin = [("debit", 500.0, "ravi@okhdfc", "411111111111"), ("Debited", 250.5, "ravi@okhdfc", "411111111112"),
           ("credit", 1000.0, "=cmd|calc", "411111111113"), ("??", 5.0, None, None)]
    for k, (dr, amt, vpa, ref) in enumerate(fin):
        d = {"app": "SMS", "platform": "android", "direction": dr, "amount": amt, "bank": "HDFC Bank",
             "upi_ref": ref, "account": "XX1234"}
        if vpa:
            d["counterparty_vpa"] = vpa
        if k == 0:
            d["source_artifact_id"] = sms
        art(4, "finance.transaction", T0 + 5000 + k, d, f"mobile:android:sms:fin={k}")
    for k in range(3):
        art(6, "chat.message", T0 + k, {"app": "iMessage", "platform": "ios"}, f"mobile:ios:sms:rowid={k}")
    art(7, "phone.device", T0, {"make": "Samsung", "model": "SM-G991B", "imei": ["351234567890123"],
                                "extraction_types": ["Logical"], "tool": "Cellebrite UFED / Physical Analyzer",
                                "tool_version": "7.60"}, "ufdr:Project;id=1", "Samsung SM-G991B")
    art(7, "phone.app", T0, {"name": "Paytm", "identifier": "net.one97.paytm", "version": "10"}, "ufdr:App;id=3")
    art(8, "web.visit", T0, {"url": "https://x"}, "table=urls;rowid=1")
    db.commit()
    case.close()
    return str(ws), case.id


def test_summary_apps_installed_usage(dev_case):
    ws, cid = dev_case
    with TestClient(create_app(ws)) as cl:
        r = cl.get(f"/api/cases/{cid}/devices/summary")
        assert r.status_code == 200, r.text
        s = r.json()
        devs = {d["evidence_id"]: d for d in s["devices"]}
        assert set(devs) == {1, 2, 3}                     # laptop evidence has no mobile data
        px = devs[1]
        assert px["model"] == "Pixel 7" and px["os_version"] == "14" and px["imei"] == ["356938035643809"]
        assert px["extraction_type"] == "Full file system" and px["tool"] == "ADB / tar" and not px["derived"]
        assert px["counts"]["recovered"] == 2 and px["counts"]["installed"] == 3 and px["counts"]["finance"] == 4
        assert px["counts"]["usage"] == 5 and px["platform"] == "android"
        assert devs[2]["derived"] and devs[2]["platform"] == "ios" and devs[2]["counts"]["records"] == 3
        assert devs[3]["source"] == "phone.device" and devs[3]["tool_version"] == "7.60"
        assert devs[3]["extraction_type"] == "Logical" and devs[3]["counts"]["installed"] == 1
        assert "UFDR" in s["empty_hint"] and "iTunes backup" in s["empty_hint"]

        a = cl.get(f"/api/cases/{cid}/devices/apps", params={"evidence_id": 1}).json()
        apps = {x["app"]: x for x in a["items"]}
        w = apps["WhatsApp"]
        assert w["locator_prefix"] == "mobile:android:whatsapp:" and w["records"] == 6
        assert w["by_type"] == {"chat.message": 5, "contact": 1} and w["recovered"] == 2
        assert w["recovered_by"] == {"wal": 1, "freelist": 1}
        assert w["first"] == "2024-06-01T00:00:00Z" and w["last"] == "2024-06-01T00:04:00Z"
        assert a["items"][0]["app"] == "WhatsApp"          # sorted by records
        assert cl.get(f"/api/cases/{cid}/devices/apps", params={"q": "imess"}).json()["total"] == 1
        pg = cl.get(f"/api/cases/{cid}/devices/apps", params={"page_size": 2, "page": 2}).json()
        assert pg["total"] == 5 and len(pg["items"]) == 2

        # "open artifacts filtered to this app": artifacts API locator prefix filter
        arts = cl.get(f"/api/cases/{cid}/artifacts", params={"locator": w["locator_prefix"]}).json()
        assert arts["total"] == 6 and {t["value"] for t in arts["types"]} == {"chat.message", "contact"}
        assert cl.get(f"/api/cases/{cid}/artifacts", params={"locator": "mobile:android:whats_pp:"}).json()["total"] == 0

        ins = cl.get(f"/api/cases/{cid}/devices/installed").json()
        assert ins["total"] == 4
        ids = {x["app_id"]: x for x in ins["items"]}
        assert ids["com.phonepe.app"]["name"] == "PhonePe" and ids["net.one97.paytm"]["evidence_id"] == 3
        assert cl.get(f"/api/cases/{cid}/devices/installed", params={"q": "paisa"}).json()["total"] == 1
        assert cl.get(f"/api/cases/{cid}/devices/installed", params={"evidence_id": 1, "page_size": 2}).json()["total"] == 3

        u = cl.get(f"/api/cases/{cid}/devices/usage", params={"evidence_id": 1}).json()
        assert u["total"] == 5 and u["bucket"] == "day"
        assert [x["key"] for x in u["series"]] == ["2024-06-01", "2024-06-02"]
        assert u["top_apps"][0] == {**u["top_apps"][0], "app": "com.whatsapp", "events": 4, "duration_s": 240.0}
        empty = cl.get(f"/api/cases/{cid}/devices/usage", params={"evidence_id": 2}).json()
        assert empty["total"] == 0 and empty["series"] == [] and empty["hint"]


def test_finance_and_csv(dev_case):
    ws, cid = dev_case
    with TestClient(create_app(ws)) as cl:
        f = cl.get(f"/api/cases/{cid}/devices/finance").json()
        assert f["total"] == 4
        assert f["totals"]["debit"] == 750.5 and f["totals"]["credit"] == 1000.0 and f["totals"]["counterparties"] == 3
        cps = {x["counterparty"]: x for x in f["by_counterparty"]}
        assert cps["ravi@okhdfc"]["count"] == 2 and cps["ravi@okhdfc"]["debit"] == 750.5
        assert "(not recorded)" in cps
        rows = {x["upi_ref"]: x for x in f["items"]}
        first = rows["411111111111"]
        assert first["direction"] == "debit" and first["amount"] == 500.0 and first["currency"] == "INR"
        assert first["source"]["type"] == "chat.message" and first["source"]["item_id"] == 4
        assert rows["411111111112"]["direction"] == "debit"
        assert [x["direction"] for x in f["items"] if x["upi_ref"] is None] == ["unknown"]
        d = cl.get(f"/api/cases/{cid}/devices/finance", params={"direction": "credit"}).json()
        assert d["total"] == 1 and d["totals"]["credit"] == 1000.0
        assert cl.get(f"/api/cases/{cid}/devices/finance", params={"counterparty": "ravi@okhdfc"}).json()["total"] == 2
        asc = cl.get(f"/api/cases/{cid}/devices/finance", params={"sort": "amount", "dir": "asc"}).json()
        assert [x["amount"] for x in asc["items"]] == [5.0, 250.5, 500.0, 1000.0]
        assert cl.get(f"/api/cases/{cid}/devices/finance", params={"evidence_id": 2}).json()["total"] == 0

        r = cl.get(f"/api/cases/{cid}/devices/finance.csv", params={"direction": "credit"})
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
        body = r.content.decode("utf-8-sig")
        rows = list(csv.reader(io.StringIO(body)))
        assert rows[0][:4] == ["artifact_id", "timestamp_utc", "direction", "amount"] and len(rows) == 2
        assert rows[1][5] == "'=cmd|calc"                      # spreadsheet formula neutralised
        assert r.headers["X-Content-SHA256"]
        audit = cl.get(f"/api/cases/{cid}/audit").json()
        log = audit if isinstance(audit, list) else audit.get("items", [])
        assert any(e.get("action") == "devices.finance_export" for e in log)


def test_empty_case(tmp_path):
    ws = tmp_path / "ws"
    case = Case.create(str(ws), "Empty", examiner="DC Test")
    case.close()
    with TestClient(create_app(str(ws))) as cl:
        s = cl.get(f"/api/cases/{case.id}/devices/summary").json()
        assert s["devices"] == [] and s["totals"]["records"] == 0 and "CLBX" in s["empty_hint"]
        assert cl.get(f"/api/cases/{case.id}/devices/apps").json()["items"] == []
        assert cl.get(f"/api/cases/{case.id}/devices/installed").json()["total"] == 0
        assert cl.get(f"/api/cases/{case.id}/devices/usage").json()["total"] == 0
        f = cl.get(f"/api/cases/{case.id}/devices/finance").json()
        assert f["total"] == 0 and f["totals"]["debit"] == 0
