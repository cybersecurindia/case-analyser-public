"""Seed a SYNTHETIC demo case for the Devices & apps page (tests/ui/devices.spec.js, screenshots).

    .venv/bin/python tests/ui/devices_seed.py <workspace>      -> prints the case ids ("Devices-Demo", "Devices-Empty")

All values are invented (no real people, numbers, accounts or devices). Three devices: an Android full-file-system
extraction (device.info + decoded apps + recovered records + packages + usage + UPI SMS transactions), an iPhone
iTunes backup (device.info + a few apps) and a Cellebrite UFDR report (phone.device + phone.app)."""
from __future__ import annotations

import json
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from analyser.core.case import Case  # noqa: E402

T0 = 1717200000.0   # 2024-06-01T00:00:00Z
DAY = 86400.0


def seed(ws: str, name: str = "Devices Demo") -> str:
    rnd = random.Random(7)
    case = Case.create(ws, name, examiner="DC Demo")
    db = case.db
    now = time.time()
    cust = case.custodian_id("Suspect A (synthetic)")
    for ev, label in ((1, "Exhibit P1 - Android FFS"), (2, "Exhibit P2 - iPhone backup"), (3, "Exhibit P3 - UFDR")):
        db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status) VALUES (?,?,?,?,?, 'done')",
                   (ev, label, f"/evidence/p{ev}", cust, now))
    iid = [0]
    aid = [0]

    def item(ev, path):
        iid[0] += 1
        db.execute("INSERT INTO items(id, evidence_id, custodian_id, vpath, name, ext, category) VALUES (?,?,?,?,?,?,?)",
                   (iid[0], ev, cust, f"ev{ev}:/{path}", path.rsplit("/", 1)[-1], path.rsplit(".", 1)[-1][:6],
                    "Database"))
        return iid[0]

    def art(i, typ, ts, title, data, loc):
        aid[0] += 1
        db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES (?,?,?,?,?,?,?,?)",
                   (aid[0], i, typ, "Data File", ts, title, json.dumps(data), loc))
        return aid[0]

    # ---- P1: Android full file system
    i = item(1, "extraction/device_info.json")
    art(i, "device.info", T0 - 2 * DAY, "Nexum NX-12 (Android 14)",
        {"make": "Nexum", "model": "NX-12", "os": "Android", "os_version": "14", "build": "UP1A.231005.007",
         "serial": "NXDEMO0012", "imei": ["990000000000012"], "phone_numbers": ["+91 90000 00012"],
         "extraction_type": "Full file system", "tool": "ADB + tar (examiner workstation)", "container": "tar",
         "extraction_start": T0 + 40 * DAY, "examiner": "DC Demo", "platform": "android"},
        "container:device_info")
    apps = [("WhatsApp", "com.whatsapp", "data/data/com.whatsapp/databases/msgstore.db",
             [("chat.message", 420), ("contact", 64), ("call", 38)], 26),
            ("Telegram", "org.telegram.messenger", "data/data/org.telegram.messenger/files/cache4.db",
             [("chat.message", 180), ("contact", 22)], 9),
            ("SMS / MMS", "com.android.providers.telephony", "data/data/com.android.providers.telephony/databases/mmssms.db",
             [("chat.message", 260)], 4),
            ("Chrome", "com.android.chrome", "data/data/com.android.chrome/app_chrome/Default/History",
             [("web.visit", 310), ("web.search", 45), ("web.download", 6)], 0),
            ("Google Maps", "com.google.android.apps.maps", "data/data/com.google.android.apps.maps/databases/gmm_storage.db",
             [("media.gps", 75)], 0),
            ("Contacts", "com.android.providers.contacts", "data/data/com.android.providers.contacts/databases/contacts2.db",
             [("contact", 212)], 3),
            ("Call log", "com.android.providers.contacts", "data/data/com.android.providers.contacts/databases/calllog.db",
             [("call", 140)], 0),
            ("Accounts", "android", "data/system_ce/0/accounts_ce.db", [("account.info", 5)], 0),
            ("Instagram", "com.instagram.android", "data/data/com.instagram.android/databases/direct.db",
             [("chat.message", 55)], 2)]
    app_item = {}
    for app, pkg, path, types, recovered in apps:
        i = app_item[app] = item(1, path)
        key = app.lower().replace(" / ", "_").replace(" ", "_")
        k = 0
        for typ, n in types:
            for _ in range(n):
                k += 1
                d = {"app": app, "platform": "android", "app_package": pkg}
                if recovered and k <= recovered:
                    d["recovered"] = rnd.choice(["wal", "freelist", "journal"])
                art(i, typ, T0 + rnd.random() * 40 * DAY, f"{app} {typ} #{k}", d, f"mobile:android:{key}:row={k}")
    i = item(1, "data/system/packages.xml")
    pk = [("com.whatsapp", "WhatsApp"), ("org.telegram.messenger", "Telegram"), ("com.android.chrome", "Chrome"),
          ("com.google.android.apps.maps", "Maps"), ("com.instagram.android", "Instagram"),
          ("com.phonepe.app", "PhonePe"), ("com.google.android.apps.nbu.paisa.user", "Google Pay"),
          ("net.one97.paytm", "Paytm"), ("in.amazon.mShop.android.shopping", "Amazon"),
          ("com.snapchat.android", "Snapchat"), ("com.truecaller", "Truecaller"), ("org.thoughtcrime.securesms", "Signal"),
          ("com.example.vaultcalc", "Calculator Vault"), ("com.android.vending", "Play Store")]
    for k, (p, n) in enumerate(pk):
        d = {"app": "packages", "platform": "android", "package": p, "name": n, "version": f"{rnd.randint(1, 30)}.{rnd.randint(0, 9)}",
             "installer": "com.android.vending"}
        if p == "com.example.vaultcalc":
            d["uninstalled"] = True
        art(i, "app.installed", T0 - (60 - k) * DAY, f"Installed {n}", d, f"mobile:android:packages:pkg={p}")
    i = item(1, "data/system/usagestats/0/daily/events")
    for day in range(35):
        for p, w in (("com.whatsapp", 8), ("com.android.chrome", 4), ("org.telegram.messenger", 3),
                     ("com.phonepe.app", 1), ("com.instagram.android", 2)):
            for _ in range(rnd.randint(0, w)):
                art(i, "app.usage", T0 + day * DAY + rnd.random() * DAY, f"{p} in foreground",
                    {"app": "usagestats", "platform": "android", "package": p, "duration_ms": rnd.randint(20, 900) * 1000},
                    f"mobile:android:usagestats:e={aid[0]}")
        for st in ("screen_on", "screen_off"):
            art(i, "device.state", T0 + day * DAY + rnd.random() * DAY, st,
                {"app": "usagestats", "platform": "android", "state": st}, f"mobile:android:usagestats:s={aid[0]}")
    sms_i = app_item["SMS / MMS"]
    cps = [("asha.demo@okaxis", "ASHA DEMO"), ("kirana.store@ybl", "KIRANA STORE"), ("rahul.x@okicici", None),
           ("9000000077@paytm", None), ("electricity.board@sbi", "STATE ELEC BOARD"), ("XXXXXX4321", None)]
    for k in range(48):
        cp, nm = cps[rnd.choice([0, 0, 1, 1, 1, 2, 3, 4, 5])]
        debit = rnd.random() < 0.75
        amt = round(rnd.choice([99, 150, 250, 499, 1200, 2000, 4500, 15000]) * (1 + rnd.random() / 10), 2)
        ts = T0 + rnd.random() * 40 * DAY
        ref = f"4{rnd.randint(10**10, 10**11 - 1)}"
        bank = rnd.choice(["DEMO Bank", "Sample Co-op Bank"])
        txt = (f"Rs.{amt:.2f} {'debited from' if debit else 'credited to'} A/c XX1234 on {time.strftime('%d-%m-%y', time.gmtime(ts))} "
               f"{'to' if debit else 'from'} VPA {cp} (UPI Ref No {ref}). -{bank} [synthetic]")
        sms = art(sms_i, "chat.message", ts, txt[:80], {"app": "SMS / MMS", "platform": "android", "sender": "AD-DEMOBK",
                                                         "text": txt}, f"mobile:android:sms_mms:fin_sms={k}")
        art(sms_i, "finance.transaction", ts, f"{'Debit' if debit else 'Credit'} INR {amt:.2f} {cp}",
            {"app": "SMS / MMS", "platform": "android", "direction": "debit" if debit else "credit", "amount": amt,
             "currency": "INR", "counterparty_vpa": cp, "counterparty_name": nm, "account": "XX1234", "upi_ref": ref,
             "bank": bank, "channel": "UPI", "source_artifact_id": sms, "sms_text": txt},
            f"mobile:android:sms_mms:fin={k}")

    # ---- P2: iPhone (iTunes backup)
    i = item(2, "Manifest.plist")
    art(i, "device.info", T0 + 41 * DAY, "iPhone (iOS 17.5)",
        {"make": "Apple", "model": "iPhone14,5", "device_name": "Demo iPhone", "os": "iOS", "os_version": "17.5",
         "serial": "DEMOSERIAL5", "imei": ["990000000000055"], "extraction_type": "iTunes backup (encrypted)",
         "tool": "iTunes / Finder backup", "extraction_start": T0 + 41 * DAY, "platform": "ios"}, "container:manifest")
    for app, path, typ, n, rec in (("iMessage", "HomeDomain/Library/SMS/sms.db", "chat.message", 140, 6),
                                   ("Safari", "HomeDomain/Library/Safari/History.db", "web.visit", 90, 0),
                                   ("Photos", "CameraRollDomain/Media/PhotoData/Photos.sqlite", "media.gps", 30, 0)):
        i = item(2, path)
        for k in range(n):
            d = {"app": app, "platform": "ios"}
            if k < rec:
                d["recovered"] = "freelist"
            art(i, typ, T0 + rnd.random() * 40 * DAY, f"{app} #{k}", d, f"mobile:ios:{app.lower()}:row={k}")
    i = item(2, "HomeDomain/Library/FrontBoard/applicationState.db")
    for b, n in (("net.whatsapp.WhatsApp", "WhatsApp"), ("com.apple.MobileSMS", "Messages"), ("com.phonepe.PhonePeApp", "PhonePe")):
        art(i, "app.installed", None, n, {"app": "applicationState", "platform": "ios", "bundle_id": b, "name": n},
            f"mobile:ios:applicationstate:b={b}")

    # ---- P3: UFDR
    i = item(3, "Report/report.xml")
    art(i, "phone.device", T0 + 42 * DAY, "Samsung-like SM-DEMO1",
        {"make": "Demo Mobile", "model": "SM-DEMO1", "os": "Android", "os_version": "13", "imei": ["990000000000099"],
         "extraction_types": ["Logical"], "tool": "Cellebrite UFED / Physical Analyzer", "tool_version": "7.60",
         "examiner": "DC Demo"}, "ufdr:Project;id=demo")
    for n, b in (("Paytm", "net.one97.paytm"), ("WhatsApp", "com.whatsapp")):
        art(i, "phone.app", None, n, {"name": n, "identifier": b, "version": "1"}, f"ufdr:App;id={b}")
    db.commit()
    cid = case.id
    case.close()
    return cid


def seed_empty(ws: str, name: str = "Devices Empty") -> str:
    """A case with only non-mobile data (empty states)."""
    case = Case.create(ws, name, examiner="DC Demo")
    case.db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1, 'Laptop', '/x', ?, 'done')",
                    (time.time(),))
    case.db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, category) VALUES (1, 1, 'ev1:/a.txt', 'a.txt', "
                    "'txt', 'Text')")
    case.db.commit()
    cid = case.id
    case.close()
    return cid


if __name__ == "__main__":
    print(seed(sys.argv[1]))
    print(seed_empty(sys.argv[1]))
