"""iOS app decoders (analyser/extract/parsers/mobile/ios) on SYNTHETIC fixtures.

Every database / file here is built in the test from the published schemas (iLEAPP, MIT, as schema reference):
fictional people, documentation phone numbers (+91 98xxx test ranges, 555 numbers), example.com / example.org URLs.
No real device data. See docs/validation/mobile-ios.md for what still needs real-device validation.
"""
from __future__ import annotations

import datetime as _dt
import gzip
import io
import plistlib
import sqlite3
import struct
import zlib

import pytest

from analyser.core.categories import ARTIFACT_TYPES
from analyser.extract import AnalyseOptions, analyse, sniff
from analyser.extract.parsers import mobile as M
from analyser.extract.parsers.mobile.ios import _common as C
from analyser.extract.parsers.mobile.ios import biome as BI
from analyser.extract.parsers.socials.protobuf import field as pf

T0 = 700000000.0                      # Cocoa seconds -> 2023-03-08T20:26:40Z
U0 = T0 + C.COCOA_EPOCH


def _db(tmp_path, name, script):
    p = tmp_path / name
    con = sqlite3.connect(p)
    con.executescript(script)
    con.commit()
    return p, con


def _run(con, name="x.sqlite", path=None, limit=10_000):
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    return M.run_sqlite(con, tables, limit, M.Ctx(name=name, path=path))


def _types(arts):
    out = {}
    for a in arts:
        out[a["type"]] = out.get(a["type"], 0) + 1
    return out


def _check_common(arts, slug_prefix="mobile:ios:"):
    for a in arts:
        assert a["locator"].startswith(slug_prefix), a["locator"]
        assert a["data"]["platform"] == "ios" and a["data"].get("app")
        assert a["category"] != "Unknown", a["type"]
        assert a["type"] in ARTIFACT_TYPES


# ====================================================================== helpers
def test_cocoa_and_unix_helpers():
    assert C.cocoa(T0) == U0
    assert C.cocoa(T0 * 1e9) == pytest.approx(U0)          # nanoseconds (iOS 11+ stores)
    assert C.cocoa(0) is None and C.cocoa(None) is None and C.cocoa("x") is None
    assert C.cocoa(C.COCOA_DISTANT_FUTURE) is None
    assert C.unix(1678307200123) == pytest.approx(1678307200.123)
    assert C.text(b"+15555550100") == "+15555550100"


def test_registry_lists_ios_decoders():
    names = {d["name"] for d in M.decoders() if d["platform"] == "ios"}
    assert {"ios.callhistory", "ios.addressbook", "ios.whatsapp", "ios.whatsapp.contacts", "ios.whatsapp.calls",
            "ios.knowledgec", "ios.interactionc", "ios.routined", "ios.photos", "ios.safari", "ios.notes",
            "ios.screentime", "ios.applicationstate", "ios.datausage", "ios.accounts", "ios.biome",
            "ios.wifi"} <= names


# ====================================================================== calls
CALLS = """
CREATE TABLE ZCALLRECORD (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZANSWERED INTEGER,
  ZCALLTYPE INTEGER, ZORIGINATED INTEGER, ZREAD INTEGER, ZDISCONNECTED_CAUSE INTEGER, ZDATE TIMESTAMP,
  ZDURATION FLOAT, ZADDRESS BLOB, ZISO_COUNTRY_CODE VARCHAR, ZLOCATION VARCHAR, ZNAME VARCHAR,
  ZSERVICE_PROVIDER VARCHAR, ZUNIQUE_ID VARCHAR, ZCALL_CATEGORY INTEGER);
CREATE TABLE ZHANDLE (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZTYPE INTEGER, ZVALUE VARCHAR,
  ZNORMALIZEDVALUE VARCHAR);
CREATE TABLE Z_2REMOTEPARTICIPANTHANDLES (Z_2REMOTEPARTICIPANTCALLS INTEGER, Z_4REMOTEPARTICIPANTHANDLES INTEGER);
"""


def test_callhistory_storedata(tmp_path):
    p, con = _db(tmp_path, "CallHistory.storedata", CALLS)
    rows = [
        (1, 1, 1, 1, 0, T0, 125.0, b"+919800000001", "in", "", "Asha Demo", "com.apple.Telephony", "u1", 1),
        (2, 1, 1, 0, 0, T0 + 60, 0.0, "+919800000002", "in", "", None, "com.apple.Telephony", "u2", 1),
        (3, 1, 0, 0, 1, T0 + 120, 0.0, "+919800000003", "in", "", None, "com.apple.Telephony", "u3", 1),
        (4, 0, 1, 1, 0, T0 + 180, 33.5, "919800000004", "", "", "Ravi Demo", "net.whatsapp.WhatsApp", "u4", 2),
        (5, 16, 1, 1, 0, T0 + 240, 10.0, "", "", "", None, "com.apple.FaceTime", "u5", 1),
    ]
    con.executemany("INSERT INTO ZCALLRECORD (Z_PK, ZCALLTYPE, ZANSWERED, ZORIGINATED, ZDISCONNECTED_CAUSE, ZDATE, "
                    "ZDURATION, ZADDRESS, ZISO_COUNTRY_CODE, ZLOCATION, ZNAME, ZSERVICE_PROVIDER, ZUNIQUE_ID, "
                    "ZCALL_CATEGORY) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.executemany("INSERT INTO ZHANDLE (Z_PK, ZTYPE, ZVALUE) VALUES (?,?,?)",
                    [(1, 2, "+919800000005"), (2, 2, "demo.user@example.com")])
    con.executemany("INSERT INTO Z_2REMOTEPARTICIPANTHANDLES VALUES (?,?)", [(5, 1), (5, 2)])
    con.commit()
    arts, comms, meta = _run(con, "CallHistory.storedata")
    _check_common(arts)
    assert meta["decoder"] == "mobile:ios:ios.callhistory" and meta["calls"] == 5
    by = {a["data"]["call_id"]: a for a in arts}
    a1 = by["u1"]["data"]
    assert a1["direction"] == "out" and a1["duration_s"] == 125.0 and a1["number"] == "+919800000001"
    assert a1["app"] == "Phone" and a1["country_code"] == "IN" and a1["time_basis"] == "utc"
    assert by["u1"]["ts"] == U0 and float(a1["ts_raw"]) == T0
    assert by["u2"]["data"]["direction"] == "in"
    assert by["u3"]["data"]["direction"] == "missed" and by["u3"]["title"].startswith("Missed call from")
    wa = by["u4"]["data"]
    assert wa["app"] == "WhatsApp" and wa["call_type"] == "Third-party app" and wa["video"] is True
    assert by["u4"]["locator"].startswith("mobile:ios:callhistory:table=ZCALLRECORD;pk=4")
    ft = by["u5"]["data"]
    assert ft["app"] == "FaceTime" and ft["participants"] == ["+919800000005", "demo.user@example.com"]
    assert all(a["type"] == "phone.call" for a in arts)
    out = [c for c in comms if c["artifact_index"] == 0]
    assert out == [{"channel": "call", "sender": "(device owner)", "recipient": "+919800000001", "ts": U0,
                    "artifact_index": 0}]
    assert sum(1 for c in comms if arts[c["artifact_index"]]["data"]["call_id"] == "u5") == 2


def test_callhistory_via_analyse_hook(tmp_path):
    """The analyse() SQLite path reaches the mobile registry before the socials / generic phone parsers."""
    p, con = _db(tmp_path, "CallHistory.storedata", CALLS)
    con.execute("INSERT INTO ZCALLRECORD (Z_PK, ZCALLTYPE, ZANSWERED, ZORIGINATED, ZDATE, ZDURATION, ZADDRESS, "
                "ZSERVICE_PROVIDER) VALUES (1, 1, 1, 0, ?, 5, '+15555550100', 'com.apple.Telephony')", (T0,))
    con.commit()
    con.close()
    data = p.read_bytes()

    def op():
        return io.BytesIO(data)
    a = analyse(op, "CallHistory.storedata", len(data), sniff(data[:65536], "CallHistory.storedata", op),
                AnalyseOptions())
    calls = [x for x in a.artifacts if x["type"] == "phone.call"]
    assert len(calls) == 1 and calls[0]["data"]["direction"] == "in"
    assert a.comms and a.comms[0]["channel"] == "call"


def test_legacy_call_history_db(tmp_path):
    p, con = _db(tmp_path, "call_history.db", "CREATE TABLE call (ROWID INTEGER PRIMARY KEY, address TEXT, "
                 "date INTEGER, duration INTEGER, flags INTEGER, id INTEGER, read INTEGER, country_code TEXT);")
    con.execute("INSERT INTO call VALUES (1, '5555550100', 1300000000, 42, 5, -1, 1, '310')")
    con.commit()
    arts, comms, meta = _run(con)
    assert arts[0]["ts"] == 1300000000 and arts[0]["data"]["direction"] == "out"
    assert comms[0]["recipient"] == arts[0]["data"]["number"]


def test_sms_db_not_claimed_by_ios_decoders(tmp_path):
    """sms.db / chat.db belong to parsers/socials/imessage.py."""
    p, con = _db(tmp_path, "sms.db", "CREATE TABLE message (ROWID INTEGER PRIMARY KEY, text TEXT, date INTEGER, "
                 "is_from_me INTEGER, handle_id INTEGER); CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT);"
                 "CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, chat_identifier TEXT, display_name TEXT);"
                 "CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);")
    r = _run(con)
    assert r is None or not r[2].get("decoder", "").startswith("mobile:ios")


# ====================================================================== contacts
def test_addressbook(tmp_path):
    p, con = _db(tmp_path, "AddressBook.sqlitedb", """
CREATE TABLE ABPerson (ROWID INTEGER PRIMARY KEY, First TEXT, Last TEXT, Middle TEXT, Organization TEXT,
  Department TEXT, Note TEXT, Kind INTEGER, Birthday TEXT, JobTitle TEXT, Nickname TEXT, Prefix TEXT, Suffix TEXT,
  CreationDate INTEGER, ModificationDate INTEGER, DisplayName TEXT, StoreID INTEGER);
CREATE TABLE ABMultiValue (UID INTEGER PRIMARY KEY, record_id INTEGER, property INTEGER, identifier INTEGER,
  label INTEGER, value TEXT, guid TEXT);
CREATE TABLE ABMultiValueLabel (value TEXT);
CREATE TABLE ABMultiValueEntry (parent_id INTEGER, key INTEGER, value TEXT);
CREATE TABLE ABMultiValueEntryKey (value TEXT);
CREATE TABLE ABGroup (ROWID INTEGER PRIMARY KEY, Name TEXT);
CREATE TABLE ABGroupMembers (UID INTEGER PRIMARY KEY, group_id INTEGER, member_type INTEGER, member_id INTEGER);
CREATE TABLE ABStore (ROWID INTEGER PRIMARY KEY, Name TEXT, MeIdentifier INTEGER);
""")
    con.executemany("INSERT INTO ABPerson (ROWID, First, Last, Organization, Note, Birthday, CreationDate, "
                    "ModificationDate, StoreID) VALUES (?,?,?,?,?,?,?,?,1)",
                    [(1, "Asha", "Demo", "Example Traders", "met at expo", "-315576000", int(T0), int(T0) + 5),
                     (2, "Owner", "Self", None, None, None, int(T0), None)])
    con.executemany("INSERT INTO ABMultiValueLabel (rowid, value) VALUES (?,?)",
                    [(1, "_$!<Mobile>!$_"), (2, "_$!<Home>!$_")])
    con.executemany("INSERT INTO ABMultiValueEntryKey (rowid, value) VALUES (?,?)",
                    [(1, "Street"), (2, "City"), (3, "Country")])
    con.executemany("INSERT INTO ABMultiValue (UID, record_id, property, label, value) VALUES (?,?,?,?,?)",
                    [(10, 1, 3, 1, "+91 98000 00001"), (11, 1, 4, 2, "asha.demo@example.com"),
                     (12, 1, 5, 2, None), (13, 2, 3, 1, "+15555550123")])
    con.executemany("INSERT INTO ABMultiValueEntry VALUES (?,?,?)",
                    [(12, 1, "1 Demo Road"), (12, 2, "Pune"), (12, 3, "India")])
    con.execute("INSERT INTO ABGroup VALUES (1, 'Suppliers')")
    con.execute("INSERT INTO ABGroupMembers (group_id, member_type, member_id) VALUES (1, 0, 1)")
    con.execute("INSERT INTO ABStore VALUES (1, 'Local', 2)")
    con.commit()
    arts, comms, meta = _run(con)
    _check_common(arts)
    assert meta["contacts"] == 2 and not comms
    a = arts[0]["data"]
    assert a["name"] == "Asha Demo" and a["phones"] == ["+91 98000 00001"] and a["emails"] == ["asha.demo@example.com"]
    assert a["phones_normalised"] == ["+919800000001"]
    assert a["org"] == "Example Traders" and a["group"] == "Suppliers" and a["birthday"] == "1991-01-01"
    addr = [e for e in a["entries"] if e["kind"] == "address"][0]
    assert addr["value"] == "1 Demo Road, Pune, India" and addr["category"] == "Home"
    assert arts[0]["ts"] == U0
    assert arts[1]["data"]["is_owner_card"] is True and "my card" in arts[1]["title"]


# ====================================================================== WhatsApp
WA = """
CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZARCHIVED INTEGER,
  ZSESSIONTYPE INTEGER, ZCONTACTJID VARCHAR, ZPARTNERNAME VARCHAR, ZLASTMESSAGEDATE TIMESTAMP);
CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZCHATSESSION INTEGER,
  ZGROUPMEMBER INTEGER, ZISFROMME INTEGER, ZMEDIAITEM INTEGER, ZMESSAGESTATUS INTEGER, ZMESSAGETYPE INTEGER,
  ZSTARRED INTEGER, ZGROUPEVENTTYPE INTEGER, ZMESSAGEDATE TIMESTAMP, ZSENTDATE TIMESTAMP, ZFROMJID VARCHAR,
  ZTOJID VARCHAR, ZTEXT VARCHAR, ZSTANZAID VARCHAR, ZPUSHNAME VARCHAR);
CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZCHATSESSION INTEGER,
  ZISADMIN INTEGER, ZMEMBERJID VARCHAR, ZCONTACTNAME VARCHAR);
CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZMESSAGE INTEGER,
  ZFILESIZE INTEGER, ZLATITUDE FLOAT, ZLONGITUDE FLOAT, ZMEDIALOCALPATH VARCHAR, ZMEDIAURL VARCHAR, ZTITLE VARCHAR,
  ZVCARDNAME VARCHAR, ZXMPPTHUMBPATH VARCHAR);
CREATE TABLE ZWAPROFILEPUSHNAME (Z_PK INTEGER PRIMARY KEY, ZJID VARCHAR, ZPUSHNAME VARCHAR);
"""


def test_whatsapp_chatstorage(tmp_path):
    p, con = _db(tmp_path, "ChatStorage.sqlite", WA)
    con.executemany("INSERT INTO ZWACHATSESSION (Z_PK, ZSESSIONTYPE, ZCONTACTJID, ZPARTNERNAME) VALUES (?,?,?,?)",
                    [(1, 0, "919800000001@s.whatsapp.net", "Asha Demo"),
                     (2, 1, "120363000000000001@g.us", "Demo Group")])
    con.executemany("INSERT INTO ZWAGROUPMEMBER (Z_PK, ZCHATSESSION, ZMEMBERJID, ZCONTACTNAME) VALUES (?,?,?,?)",
                    [(1, 2, "919800000002@s.whatsapp.net", "Ravi Demo"),
                     (2, 2, "919800000003@s.whatsapp.net", "Meena Demo")])
    msgs = [
        (1, 1, None, 0, None, 0, T0, "919800000001@s.whatsapp.net", None, "hello from asha", "S1"),
        (2, 1, None, 1, None, 0, T0 + 10, None, "919800000001@s.whatsapp.net", "reply", "S2"),
        (3, 1, None, 0, 1, 1, T0 + 20, "919800000001@s.whatsapp.net", None, None, "S3"),
        (4, 2, 1, 0, 2, 5, T0 + 30, "120363000000000001@g.us", None, None, "S4"),
        (5, 2, None, 1, None, 0, T0 + 40, None, "120363000000000001@g.us", "group msg", "S5"),
        (6, 1, None, 0, None, 14, T0 + 50, "919800000001@s.whatsapp.net", None, None, "S6"),
        (7, 2, 2, 0, None, 6, T0 + 60, "120363000000000001@g.us", None, None, "S7"),
    ]
    con.executemany("INSERT INTO ZWAMESSAGE (Z_PK, ZCHATSESSION, ZGROUPMEMBER, ZISFROMME, ZMEDIAITEM, ZMESSAGETYPE, "
                    "ZMESSAGEDATE, ZFROMJID, ZTOJID, ZTEXT, ZSTANZAID) VALUES (?,?,?,?,?,?,?,?,?,?,?)", msgs)
    con.executemany("INSERT INTO ZWAMEDIAITEM (Z_PK, ZMESSAGE, ZMEDIALOCALPATH, ZLATITUDE, ZLONGITUDE, ZFILESIZE) "
                    "VALUES (?,?,?,?,?,?)",
                    [(1, 3, "Media/919800000001@s.whatsapp.net/a/b/IMG-0001.jpg", 0.0, 0.0, 2048),
                     (2, 4, None, 18.52043, 73.85674, None)])
    con.execute("INSERT INTO ZWAPROFILEPUSHNAME (ZJID, ZPUSHNAME) VALUES ('919800000001@s.whatsapp.net', 'Asha')")
    con.commit()
    arts, comms, meta = _run(con, "ChatStorage.sqlite",
                             "/private/var/mobile/Containers/Shared/AppGroup/X/ChatStorage.sqlite")
    _check_common(arts)
    assert meta["messages"] == 7 and meta["chats"] == 2 and meta["locations"] == 1 and meta["app"] == "WhatsApp (iOS)"
    msgs_ = [a for a in arts if a["type"] == "chat.message"]
    m1, m2, m3, m4, m5, m6, m7 = msgs_
    assert m1["data"]["sender"] == "+919800000001" and m1["data"]["chat"] == "Asha Demo"
    assert m1["data"]["sender_name"] == "Asha" and m1["ts"] == U0
    assert m2["data"]["sender"] == "(device owner)" and m2["data"]["direction"] == "out"
    assert m3["data"]["attachment"].endswith("IMG-0001.jpg") and m3["data"]["message_type"] == "image"
    assert m3["data"]["attachment_container_path"].startswith("Message/Media/")
    assert "lat" not in m3["data"]                       # 0,0 is "no location"
    assert m4["data"]["sender"] == "+919800000002" and m4["data"]["chat_type"] == "group"
    assert m4["data"]["lat"] == 18.52043 and m4["data"]["message_type"] == "location"
    assert m6["data"]["deleted_by_sender"] is True
    gps = [a for a in arts if a["type"] == "media.gps"]
    assert len(gps) == 1 and gps[0]["data"]["lon"] == 73.85674 and gps[0]["ts"] == U0 + 30
    assert arts.index(gps[0]) == len(arts) - 1         # appended after messages
    # comms: direct both ways, group fan-out; system message (type 6) has none
    c_idx = {c["artifact_index"] for c in comms}
    assert 6 not in c_idx
    assert {"channel": "chat", "sender": "+919800000001", "recipient": "(device owner)", "ts": U0,
            "artifact_index": 0} in comms
    grp = [c for c in comms if c["artifact_index"] == 3]
    assert {c["recipient"] for c in grp} == {"(device owner)", "+919800000003"}
    assert {c["recipient"] for c in comms if c["artifact_index"] == 4} == {"+919800000002", "+919800000003"}


def test_whatsapp_contactsv2_and_calls(tmp_path):
    p, con = _db(tmp_path, "ContactsV2.sqlite", """
CREATE TABLE ZWAADDRESSBOOKCONTACT (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER,
  ZABOUTTIMESTAMP TIMESTAMP, ZABOUTTEXT VARCHAR, ZFULLNAME VARCHAR, ZGIVENNAME VARCHAR, ZIDENTIFIER VARCHAR,
  ZPHONENUMBER VARCHAR, ZPHONENUMBERLABEL VARCHAR, ZWHATSAPPID VARCHAR);""")
    con.execute("INSERT INTO ZWAADDRESSBOOKCONTACT (ZFULLNAME, ZPHONENUMBER, ZPHONENUMBERLABEL, ZWHATSAPPID, "
                "ZABOUTTEXT, ZABOUTTIMESTAMP) VALUES ('Asha Demo', '+91 98000 00001', '_$!<Mobile>!$_', "
                "'919800000001@s.whatsapp.net', 'Busy', ?)", (T0,))
    con.commit()
    arts, _, meta = _run(con, "ContactsV2.sqlite")
    _check_common(arts)
    d = arts[0]["data"]
    assert arts[0]["type"] == "contact" and d["whatsapp_party"] == "+919800000001" and d["phone_label"] == "Mobile"
    assert d["about_ts"] == U0 and meta["decoder"] == "mobile:ios:ios.whatsapp.contacts"

    p, con = _db(tmp_path, "CallHistory.sqlite", """
CREATE TABLE ZWAAGGREGATECALLEVENT (Z_PK INTEGER PRIMARY KEY, ZINCOMING INTEGER, ZVIDEO INTEGER, ZMISSED INTEGER);
CREATE TABLE ZWACDCALLEVENT (Z_PK INTEGER PRIMARY KEY, Z1CALLEVENTS INTEGER, ZOUTCOME INTEGER, ZDATE TIMESTAMP,
  ZDURATION FLOAT, ZCALLIDSTRING VARCHAR, ZGROUPCALLCREATORUSERJIDSTRING VARCHAR);
CREATE TABLE ZWACDCALLEVENTPARTICIPANT (Z_PK INTEGER PRIMARY KEY, Z1PARTICIPANTS INTEGER, ZJIDSTRING VARCHAR);""")
    con.executemany("INSERT INTO ZWAAGGREGATECALLEVENT VALUES (?,?,?,?)", [(1, 1, 0, 1), (2, 0, 1, 0)])
    con.executemany("INSERT INTO ZWACDCALLEVENT (Z_PK, Z1CALLEVENTS, ZOUTCOME, ZDATE, ZDURATION, ZCALLIDSTRING) "
                    "VALUES (?,?,?,?,?,?)", [(1, 1, 1, T0, 0, "C1"), (2, 2, 0, T0 + 100, 61, "C2")])
    con.executemany("INSERT INTO ZWACDCALLEVENTPARTICIPANT (Z1PARTICIPANTS, ZJIDSTRING) VALUES (?,?)",
                    [(1, "919800000001@s.whatsapp.net"), (2, "919800000002@s.whatsapp.net")])
    con.commit()
    arts, comms, meta = _run(con, "CallHistory.sqlite")
    _check_common(arts)
    assert [a["data"]["direction"] for a in arts] == ["missed", "out"]
    assert arts[1]["data"]["video"] is True and arts[1]["data"]["duration_s"] == 61
    assert comms[1] == {"channel": "call", "sender": "(device owner)", "recipient": "+919800000002",
                        "ts": U0 + 100, "artifact_index": 1}


# ====================================================================== KnowledgeC / interactionC
KC = """
CREATE TABLE ZOBJECT (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZSOURCE INTEGER,
  ZSTRUCTUREDMETADATA INTEGER, ZSECONDSFROMGMT INTEGER, ZVALUEINTEGER INTEGER, ZCREATIONDATE TIMESTAMP,
  ZSTARTDATE TIMESTAMP, ZENDDATE TIMESTAMP, ZVALUEDOUBLE FLOAT, ZSTREAMNAME VARCHAR, ZVALUESTRING VARCHAR,
  ZUUID VARCHAR);
CREATE TABLE ZSOURCE (Z_PK INTEGER PRIMARY KEY, ZBUNDLEID VARCHAR, ZDEVICEID VARCHAR);
CREATE TABLE ZSTRUCTUREDMETADATA (Z_PK INTEGER PRIMARY KEY, Z_DKAPPLICATIONMETADATAKEY__LAUNCHREASON VARCHAR,
  Z_DKNOTIFICATIONUSAGEMETADATAKEY__BUNDLEID VARCHAR, Z_DKDIGITALHEALTHMETADATAKEY__WEBDOMAIN VARCHAR,
  Z_DKDIGITALHEALTHMETADATAKEY__WEBPAGEURL VARCHAR, Z_DKSAFARIHISTORYMETADATAKEY__TITLE VARCHAR);
"""


def test_knowledgec(tmp_path):
    p, con = _db(tmp_path, "knowledgeC.db", KC)
    con.executemany("INSERT INTO ZSTRUCTUREDMETADATA VALUES (?,?,?,?,?,?)",
                    [(1, "com.apple.springboard.launch", None, None, None, None),
                     (2, None, "net.whatsapp.WhatsApp", None, None, None),
                     (3, None, None, "example.org", "https://example.org/a", None),
                     (4, None, None, None, None, "Example page")])
    con.execute("INSERT INTO ZSOURCE VALUES (1, NULL, NULL)")
    con.execute("INSERT INTO ZSOURCE VALUES (2, NULL, 'PEER-DEVICE-1')")
    rows = [
        (1, 1, 1, 19800, None, T0, T0 + 90, None, "/app/inFocus", "com.apple.mobilesafari"),
        (2, 1, None, 19800, 1, T0 + 100, T0 + 160, None, "/device/isLocked", None),
        (3, 1, None, 19800, 0, T0 + 200, T0 + 210, None, "/display/isBacklit", None),
        (4, 1, 2, 19800, None, T0 + 300, T0 + 300, None, "/notification/usage", "Receive"),
        (5, 2, 3, 19800, None, T0 + 400, T0 + 460, None, "/app/webUsage", "com.apple.mobilesafari"),
        (6, 1, 4, 19800, None, T0 + 500, T0 + 500, None, "/safari/history", "https://example.com/x"),
        (7, 1, None, 19800, 42, T0 + 600, T0 + 600, None, "/device/batteryPercentage", None),
        (8, 1, None, 19800, None, T0 + 700, T0 + 700, None, "/portrait/topic", "demo"),
    ]
    con.executemany("INSERT INTO ZOBJECT (Z_PK, ZSOURCE, ZSTRUCTUREDMETADATA, ZSECONDSFROMGMT, ZVALUEINTEGER, "
                    "ZSTARTDATE, ZENDDATE, ZVALUEDOUBLE, ZSTREAMNAME, ZVALUESTRING) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    rows)
    con.commit()
    arts, comms, meta = _run(con, "knowledgeC.db")
    _check_common(arts)
    assert _types(arts) == {"app.usage": 2, "device.state": 3, "app.notification": 1, "web.visit": 1,
                            "phone.event": 1}
    f = arts[0]["data"]
    assert f["usage_kind"] == "in_focus" and f["bundle_id"] == "com.apple.mobilesafari" and f["duration_s"] == 90
    assert f["launch_reason"] == "com.apple.springboard.launch" and f["utc_offset_s"] == 19800
    assert arts[0]["ts"] == U0 and f["time_basis"] == "utc"
    assert arts[1]["data"]["state"] == "locked" and arts[1]["data"]["value"] is True and "locked" in arts[1]["title"]
    assert arts[2]["data"]["value"] is False and "screen off" in arts[2]["title"]
    assert arts[3]["data"]["bundle_id"] == "net.whatsapp.WhatsApp" and arts[3]["data"]["event"] == "Receive"
    w = arts[4]["data"]
    assert w["domain"] == "example.org" and w["url"] == "https://example.org/a"
    assert w["synced_from_other_device"] is True and w["source_device_id"] == "PEER-DEVICE-1"
    assert arts[5]["data"]["url"] == "https://example.com/x" and arts[5]["data"]["title"] == "Example page"
    assert arts[6]["data"]["value"] == 42
    assert arts[7]["data"]["stream"] == "/portrait/topic"
    assert meta["streams"]["/app/inFocus"] == 1


def test_interactionc(tmp_path):
    p, con = _db(tmp_path, "interactionC.db", """
CREATE TABLE ZINTERACTIONS (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZDIRECTION INTEGER,
  ZISRESPONSE INTEGER, ZMECHANISM INTEGER, ZRECIPIENTCOUNT INTEGER, ZSENDER INTEGER, ZCREATIONDATE TIMESTAMP,
  ZENDDATE TIMESTAMP, ZSTARTDATE TIMESTAMP, ZACCOUNT VARCHAR, ZBUNDLEID VARCHAR, ZDOMAINIDENTIFIER VARCHAR,
  ZGROUPNAME VARCHAR, ZTARGETBUNDLEID VARCHAR, ZCONTENTURL VARCHAR);
CREATE TABLE ZCONTACTS (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZDISPLAYNAME VARCHAR,
  ZIDENTIFIER VARCHAR, ZPERSONID VARCHAR);""")
    con.execute("INSERT INTO ZCONTACTS VALUES (1, 1, 1, 'Asha Demo', '+919800000001', 'P1')")
    con.execute("INSERT INTO ZINTERACTIONS (ZDIRECTION, ZMECHANISM, ZRECIPIENTCOUNT, ZSENDER, ZSTARTDATE, ZENDDATE, "
                "ZBUNDLEID, ZGROUPNAME) VALUES (1, 4, 1, 1, ?, ?, 'com.apple.MobileSMS', NULL)", (T0, T0))
    con.commit()
    arts, comms, meta = _run(con, "interactionC.db")
    _check_common(arts)
    d = arts[0]["data"]
    assert arts[0]["type"] == "phone.event" and d["event_kind"] == "contact_interaction"
    assert d["sender_party"] == "+919800000001" and d["direction_raw"] == 1 and not comms


# ====================================================================== Biome SEGB
def _segb_v1(records):
    """records: [(state, ts, payload)] -> SEGB v1 bytes."""
    body = bytearray()
    pos = 56
    for st, ts, data in records:
        rec = struct.pack("<iiddIi", len(data), st, ts, ts, zlib.crc32(data), 0) + data
        body += rec
        pos += len(rec)
        if pos % 8:
            body += b"\0" * (8 - pos % 8)
            pos += 8 - pos % 8
    header = struct.pack("<I", 56 + len(body)) + b"\0" * 48 + b"SEGB"
    return header + bytes(body)


def _segb_v2(records):
    body = bytearray()
    trailer = bytearray()
    rel = 0
    for st, ts, data in records:
        entry = struct.pack("<Ii", zlib.crc32(data), 0) + data
        body += entry
        eo = rel + len(entry)
        trailer += struct.pack("<iid", eo, st, ts)
        pad = (4 - eo % 4) % 4
        body += b"\0" * pad
        rel = eo + pad
    header = struct.pack("<4sid16s", b"SEGB", len(records), T0, b"\0" * 16)
    return header + bytes(body) + bytes(trailer)


def _infocus(bundle, starting, t):
    return pf(1, "com.apple.springboard") + pf(3, starting) + pf(4, float(t)) + pf(6, bundle) + pf(9, "1.0")


def _runf(buf, name="0", path=None):
    def op():
        return io.BytesIO(buf)
    return M.run_file(op, buf[:65536], len(buf), 10_000, M.Ctx(name=name, path=path))


@pytest.mark.parametrize("builder", [_segb_v1, _segb_v2])
def test_biome_infocus(builder):
    buf = builder([(1, T0, _infocus("com.example.chat", 1, T0)),
                   (3, T0 + 5, _infocus("com.example.maps", 0, T0 + 5)),
                   (1, T0 + 9, _infocus("com.example.bank", 1, T0 + 9))])
    assert BI.is_segb(buf[:64]) == (1 if builder is _segb_v1 else 2)
    path = "/private/var/mobile/Library/Biome/streams/restricted/App.InFocus/local/7362"
    arts, comms, meta = _runf(buf, path=path)
    _check_common(arts)
    assert meta["stream"] == "App.InFocus" and meta["segb_version"] in (1, 2) and len(arts) == 3
    a0, a1, a2 = arts
    assert a0["type"] == "app.usage" and a0["data"]["bundle_id"] == "com.example.chat"
    assert a0["data"]["starting"] is True and a0["ts"] == U0 and a0["data"]["crc_ok"] is True
    assert a0["data"]["launch_reason"] == "com.apple.springboard" and a0["data"]["raw_hex"]
    assert a1["data"]["segb_state"] == "deleted" and a1["data"]["deleted"] is True
    assert "left foreground" in a1["title"] and a2["ts"] == U0 + 9
    # without a path the stream is inferred from the field shape
    arts2, _, meta2 = _runf(buf, path=None)
    assert all(a["type"] == "app.usage" for a in arts2) and "inferred" in arts2[0]["data"]["stream"]


def test_biome_notification_and_generic():
    n = pf(1, "uid-1") + pf(2, float(T0)) + pf(3, 1) + pf(4, "net.whatsapp.WhatsApp") + pf(8, "Asha Demo") + \
        pf(9, "") + pf(18, 12)
    buf = _segb_v2([(1, T0, n)])
    arts, _, meta = _runf(buf, path="/x/Biome/streams/restricted/Notification.Usage/local/1")
    d = arts[0]["data"]
    assert arts[0]["type"] == "app.notification" and d["event"] == "Receive" and d["notification_title"] == "Asha Demo"
    assert d["bundle_id"] == "net.whatsapp.WhatsApp" and d["body_length"] == 12
    g = pf(1, pf(1, "nested text") + pf(2, 7)) + pf(2, 5)
    arts, _, meta = _runf(_segb_v1([(1, T0, g)]), path="/x/Biome/streams/public/Some.Stream/local/1")
    assert arts[0]["type"] == "phone.event" and arts[0]["data"]["fields"] == {"1": {"1": "nested text", "2": 7},
                                                                                "2": 5}


def test_biome_backlight_and_webusage():
    buf = _segb_v1([(1, T0, pf(1, float(T0)) + pf(2, 3))])
    arts, _, _ = _runf(buf, path="/x/Biome/streams/public/Backlight/local/1")
    assert arts[0]["type"] == "device.state" and arts[0]["data"]["value"] == 3
    w = pf(1, "g") + pf(2, float(T0)) + pf(4, "https://example.org/p") + pf(5, "example.org") + \
        pf(6, "com.apple.mobilesafari")
    arts, _, _ = _runf(_segb_v2([(1, T0, w)]), path="/x/Biome/streams/restricted/App.WebUsage/local/1")
    assert arts[0]["data"]["domain"] == "example.org" and arts[0]["data"]["usage_kind"] == "web_usage"


def test_biome_corrupt_is_safe():
    buf = b"SEGB" + struct.pack("<i", 1000) + b"\0" * 40
    r = _runf(buf)
    assert r is None or r[0] == [] or isinstance(r[2], dict)


# ====================================================================== locations
def test_routined_cache_and_local(tmp_path):
    p, con = _db(tmp_path, "Cache.sqlite", """
CREATE TABLE ZRTCLLOCATIONMO (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZALTITUDE FLOAT,
  ZCOURSE FLOAT, ZHORIZONTALACCURACY FLOAT, ZLATITUDE FLOAT, ZLONGITUDE FLOAT, ZSPEED FLOAT, ZTIMESTAMP TIMESTAMP,
  ZVERTICALACCURACY FLOAT);
CREATE TABLE ZRTVISITMO (Z_PK INTEGER PRIMARY KEY, ZENTRYDATE TIMESTAMP, ZEXITDATE TIMESTAMP,
  ZLOCATIONLATITUDE FLOAT, ZLOCATIONLONGITUDE FLOAT, ZLOCATIONUNCERTAINTY FLOAT, ZCONFIDENCE FLOAT);""")
    con.executemany("INSERT INTO ZRTCLLOCATIONMO (ZALTITUDE, ZHORIZONTALACCURACY, ZLATITUDE, ZLONGITUDE, ZSPEED, "
                    "ZTIMESTAMP) VALUES (?,?,?,?,?,?)",
                    [(560.0, 10.0, 18.5204, 73.8567, -1.0, T0), (0, 0, 0.0, 0.0, 0, T0 + 1)])
    con.execute("INSERT INTO ZRTVISITMO (ZENTRYDATE, ZEXITDATE, ZLOCATIONLATITUDE, ZLOCATIONLONGITUDE, "
                "ZLOCATIONUNCERTAINTY, ZCONFIDENCE) VALUES (?,?,19.076,72.8777,50,1.0)", (T0 + 3600, T0 + 7200))
    con.commit()
    arts, _, meta = _run(con, "Cache.sqlite")
    _check_common(arts)
    assert [a["type"] for a in arts] == ["media.gps", "media.gps"]
    fix, visit = arts
    assert fix["data"]["lat"] == 18.5204 and fix["data"]["alt"] == 560.0 and "speed_mps" not in fix["data"]
    assert visit["data"]["location_kind"] == "visit" and visit["data"]["duration_s"] == 3600
    assert meta["locations"] == {"fixes": 1, "visit": 1}

    p, con = _db(tmp_path, "Local.sqlite", """
CREATE TABLE ZRTLEARNEDLOCATIONOFINTERESTVISITMO (Z_PK INTEGER PRIMARY KEY, ZENTRYDATE TIMESTAMP,
  ZEXITDATE TIMESTAMP, ZLOCATIONLATITUDE FLOAT, ZLOCATIONLONGITUDE FLOAT, ZLOCATIONHORIZONTALUNCERTAINTY FLOAT,
  ZCONFIDENCE FLOAT, ZLOCATIONOFINTEREST INTEGER);
CREATE TABLE ZRTLEARNEDVISITMO (Z_PK INTEGER PRIMARY KEY, ZENTRYDATE TIMESTAMP, ZEXITDATE TIMESTAMP,
  ZLOCATIONLATITUDE FLOAT, ZLOCATIONLONGITUDE FLOAT, ZLOCATIONUNCERTAINTY FLOAT, ZCONFIDENCE FLOAT, ZPLACE INTEGER);
CREATE TABLE ZRTLEARNEDPLACEMO (Z_PK INTEGER PRIMARY KEY, ZCUSTOMLABEL VARCHAR, ZMAPITEM INTEGER);
CREATE TABLE ZRTMAPITEMMO (Z_PK INTEGER PRIMARY KEY, ZNAME VARCHAR, ZCATEGORY VARCHAR);
CREATE TABLE ZRTADDRESSMO (Z_PK INTEGER PRIMARY KEY, ZMAPITEM INTEGER, ZTHOROUGHFARE VARCHAR,
  ZSUBTHOROUGHFARE VARCHAR, ZLOCALITY VARCHAR, ZADMINISTRATIVEAREA VARCHAR, ZPOSTALCODE VARCHAR, ZCOUNTRY VARCHAR);""")
    con.execute("INSERT INTO ZRTLEARNEDLOCATIONOFINTERESTVISITMO (ZENTRYDATE, ZEXITDATE, ZLOCATIONLATITUDE, "
                "ZLOCATIONLONGITUDE, ZLOCATIONHORIZONTALUNCERTAINTY) VALUES (?,?,28.6139,77.209,30)", (T0, T0 + 600))
    con.execute("INSERT INTO ZRTMAPITEMMO VALUES (1, 'Demo Cafe', 'cafe')")
    con.execute("INSERT INTO ZRTADDRESSMO VALUES (1, 1, 'Demo Road', '12', 'Pune', 'MH', '411001', 'India')")
    con.execute("INSERT INTO ZRTLEARNEDPLACEMO VALUES (1, NULL, 1)")
    con.execute("INSERT INTO ZRTLEARNEDVISITMO (ZENTRYDATE, ZEXITDATE, ZLOCATIONLATITUDE, ZLOCATIONLONGITUDE, ZPLACE) "
                "VALUES (?,?,18.53,73.84,1)", (T0 + 10, T0 + 20))
    con.commit()
    arts, _, meta = _run(con, "Local.sqlite")
    kinds = {a["data"]["location_kind"]: a["data"] for a in arts}
    assert kinds["significant_visit"]["accuracy_m"] == 30 and kinds["significant_visit"]["exit_ts"] == U0 + 600
    lv = kinds["learned_visit"]
    assert lv["place_name"] == "Demo Cafe" and lv["address"] == "12 Demo Road, Pune, MH 411001, India"


def test_photos_sqlite(tmp_path):
    p, con = _db(tmp_path, "Photos.sqlite", """
CREATE TABLE ZASSET (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, Z_OPT INTEGER, ZFAVORITE INTEGER, ZHIDDEN INTEGER,
  ZKIND INTEGER, ZTRASHEDSTATE INTEGER, ZADDEDDATE TIMESTAMP, ZDATECREATED TIMESTAMP, ZMODIFICATIONDATE TIMESTAMP,
  ZTRASHEDDATE TIMESTAMP, ZLATITUDE FLOAT, ZLONGITUDE FLOAT, ZDIRECTORY VARCHAR, ZFILENAME VARCHAR, ZUUID VARCHAR,
  ZUNIFORMTYPEIDENTIFIER VARCHAR);
CREATE TABLE ZADDITIONALASSETATTRIBUTES (Z_PK INTEGER PRIMARY KEY, ZASSET INTEGER, ZORIGINALFILENAME VARCHAR,
  ZTIMEZONENAME VARCHAR, ZIMPORTEDBYBUNDLEIDENTIFIER VARCHAR);""")
    con.executemany("INSERT INTO ZASSET (Z_PK, ZHIDDEN, ZKIND, ZTRASHEDSTATE, ZDATECREATED, ZTRASHEDDATE, ZLATITUDE, "
                    "ZLONGITUDE, ZDIRECTORY, ZFILENAME, ZUUID) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    [(1, 0, 0, 0, T0, None, 18.5204, 73.8567, "DCIM/100APPLE", "IMG_0001.HEIC", "U1"),
                     (2, 1, 1, 1, T0 + 1, T0 + 99, -180.0, -180.0, "DCIM/100APPLE", "IMG_0002.MOV", "U2")])
    con.execute("INSERT INTO ZADDITIONALASSETATTRIBUTES (ZASSET, ZORIGINALFILENAME, ZTIMEZONENAME) "
                "VALUES (1, 'IMG_0001.HEIC', 'Asia/Kolkata')")
    con.commit()
    arts, _, meta = _run(con, "Photos.sqlite")
    _check_common(arts)
    assert meta["geotagged"] == 1 and meta["trashed"] == 1
    g, nogps = arts
    assert g["type"] == "media.gps" and g["data"]["lat"] == 18.5204 and g["data"]["location_kind"] == "photo"
    assert g["data"]["device_path"] == "/private/var/mobile/Media/DCIM/100APPLE/IMG_0001.HEIC"
    assert g["data"]["time_zone_name"] == "Asia/Kolkata"
    assert nogps["type"] == "photos.metadata" and nogps["data"]["trashed"] is True and nogps["data"]["hidden"] is True
    assert nogps["data"]["trashed_ts"] == U0 + 99 and "[recently deleted]" in nogps["title"]


# ====================================================================== Safari / Notes
def test_safari_history(tmp_path):
    p, con = _db(tmp_path, "History.db", """
CREATE TABLE history_items (id INTEGER PRIMARY KEY, url TEXT, domain_expansion TEXT, visit_count INTEGER);
CREATE TABLE history_visits (id INTEGER PRIMARY KEY, history_item INTEGER, visit_time REAL, title TEXT,
  load_successful BOOLEAN, http_non_get BOOLEAN, synthesized BOOLEAN, redirect_source INTEGER,
  redirect_destination INTEGER, origin INTEGER);
CREATE TABLE history_tombstones (id INTEGER PRIMARY KEY, start_time REAL, end_time REAL, url TEXT);""")
    con.execute("INSERT INTO history_items VALUES (1, 'https://example.com/page', 'example', 2)")
    con.execute("INSERT INTO history_visits (id, history_item, visit_time, title, load_successful, origin) "
                "VALUES (1, 1, ?, 'Example', 1, 1)", (T0,))
    con.execute("INSERT INTO history_tombstones VALUES (1, ?, ?, 'https://example.net/cleared')", (T0, T0 + 9))
    con.commit()
    arts, _, meta = _run(con, "History.db")
    _check_common(arts)
    v, t = arts
    assert v["type"] == "web.visit" and v["data"]["url"] == "https://example.com/page" and v["ts"] == U0
    assert v["data"]["visit_origin"] == "synced (iCloud)" and meta["synced_visits"] == 1
    assert t["data"]["history_cleared"] is True and t["ts"] is None and meta["tombstones"] == 1


def _note_blob(txt):
    note = pf(2, txt)
    doc = pf(1, 0) + pf(2, 0) + pf(3, note)
    return gzip.compress(pf(1, 0) + pf(2, doc))


def test_notes_notestore(tmp_path):
    p, con = _db(tmp_path, "NoteStore.sqlite", """
CREATE TABLE ZICCLOUDSYNCINGOBJECT (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, ZFOLDER INTEGER,
  ZISPASSWORDPROTECTED INTEGER, ZMARKEDFORDELETION INTEGER, ZISPINNED INTEGER, ZCREATIONDATE1 TIMESTAMP,
  ZCREATIONDATE3 TIMESTAMP, ZMODIFICATIONDATE1 TIMESTAMP, ZTITLE1 VARCHAR, ZTITLE2 VARCHAR, ZSNIPPET VARCHAR,
  ZPASSWORDHINT VARCHAR, ZNOTEDATA INTEGER);
CREATE TABLE ZICNOTEDATA (Z_PK INTEGER PRIMARY KEY, Z_ENT INTEGER, ZNOTE INTEGER, ZDATA BLOB);""")
    con.execute("INSERT INTO ZICCLOUDSYNCINGOBJECT (Z_PK, ZTITLE2) VALUES (1, 'Notes')")
    con.execute("INSERT INTO ZICCLOUDSYNCINGOBJECT (Z_PK, ZFOLDER, ZCREATIONDATE3, ZMODIFICATIONDATE1, ZTITLE1, "
                "ZSNIPPET, ZISPASSWORDPROTECTED) VALUES (2, 1, ?, ?, 'Shopping', 'milk', 0)", (T0, T0 + 5))
    con.execute("INSERT INTO ZICCLOUDSYNCINGOBJECT (Z_PK, ZFOLDER, ZCREATIONDATE1, ZTITLE1, ZISPASSWORDPROTECTED, "
                "ZPASSWORDHINT, ZMARKEDFORDELETION) VALUES (3, 1, ?, 'Secret', 1, 'pet', 1)", (T0 + 9,))
    con.execute("INSERT INTO ZICNOTEDATA (ZNOTE, ZDATA) VALUES (2, ?)", (_note_blob("Shopping\nmilk, eggs"),))
    con.execute("INSERT INTO ZICNOTEDATA (ZNOTE, ZDATA) VALUES (3, ?)", (b"\x01\x02encrypted",))
    con.commit()
    arts, _, meta = _run(con, "NoteStore.sqlite")
    _check_common(arts)
    a, b = arts
    assert a["type"] == "note" and a["data"]["text"] == "Shopping\nmilk, eggs" and a["data"]["folder"] == "Notes"
    assert a["ts"] == U0 and a["data"]["modified_ts"] == U0 + 5
    assert b["data"]["encrypted"] is True and "text" not in b["data"] and "[locked]" in b["title"]
    assert b["data"]["marked_for_deletion"] is True and meta["locked"] == 1


# ====================================================================== system stores
def test_screentime(tmp_path):
    p, con = _db(tmp_path, "RMAdminStore-Local.sqlite", """
CREATE TABLE ZUSAGEBLOCK (Z_PK INTEGER PRIMARY KEY, ZUSAGE INTEGER, ZSTARTDATE TIMESTAMP,
  ZSCREENTIMEINSECONDS FLOAT);
CREATE TABLE ZUSAGECATEGORY (Z_PK INTEGER PRIMARY KEY, ZBLOCK INTEGER, ZIDENTIFIER VARCHAR,
  ZTOTALTIMEINSECONDS FLOAT);
CREATE TABLE ZUSAGETIMEDITEM (Z_PK INTEGER PRIMARY KEY, ZCATEGORY INTEGER, ZBUNDLEIDENTIFIER VARCHAR,
  ZDOMAIN VARCHAR, ZTOTALTIMEINSECONDS FLOAT);
CREATE TABLE ZUSAGECOUNTEDITEM (Z_PK INTEGER PRIMARY KEY, ZBLOCK INTEGER, ZBUNDLEIDENTIFIER VARCHAR,
  ZNUMBEROFPICKUPS INTEGER, ZNUMBEROFNOTIFICATIONS INTEGER);
CREATE TABLE ZUSAGE (Z_PK INTEGER PRIMARY KEY, ZUSER INTEGER, ZDEVICE INTEGER);
CREATE TABLE ZCOREUSER (Z_PK INTEGER PRIMARY KEY, ZGIVENNAME VARCHAR, ZFAMILYNAME VARCHAR, ZAPPLEID VARCHAR);
CREATE TABLE ZCOREDEVICE (Z_PK INTEGER PRIMARY KEY, ZNAME VARCHAR);""")
    con.execute("INSERT INTO ZCOREUSER VALUES (1, 'Owner', 'Demo', 'owner@example.com')")
    con.execute("INSERT INTO ZCOREDEVICE VALUES (1, 'Demo iPhone')")
    con.execute("INSERT INTO ZUSAGE VALUES (1, 1, 1)")
    con.execute("INSERT INTO ZUSAGEBLOCK VALUES (1, 1, ?, 900)", (T0,))
    con.execute("INSERT INTO ZUSAGECATEGORY VALUES (1, 1, 'DH0001', 600)")
    con.execute("INSERT INTO ZUSAGETIMEDITEM VALUES (1, 1, 'net.whatsapp.WhatsApp', NULL, 600)")
    con.execute("INSERT INTO ZUSAGECOUNTEDITEM VALUES (1, 1, 'net.whatsapp.WhatsApp', 3, 7)")
    con.commit()
    arts, _, meta = _run(con, "RMAdminStore-Local.sqlite")
    _check_common(arts)
    t, c = arts
    assert t["data"]["duration_s"] == 600 and t["data"]["user"] == "Owner Demo" and t["data"]["device_name"] == "Demo iPhone"
    assert c["data"]["pickups"] == 3 and c["data"]["notifications"] == 7 and c["ts"] == U0


def test_applicationstate(tmp_path):
    U = plistlib.UID
    arch = {"$archiver": "NSKeyedArchiver", "$version": 100000, "$top": {"root": U(1)},
            "$objects": ["$null", {"NS.keys": [U(2), U(3), U(4)], "NS.objects": [U(5), U(6), U(7)], "$class": U(8)},
                         "bundleIdentifier", "bundlePath", "sandboxPath", "com.example.demo",
                         "/private/var/containers/Bundle/Application/AAAA/Demo.app",
                         "/private/var/mobile/Containers/Data/Application/BBBB",
                         {"$classname": "NSDictionary", "$classes": ["NSDictionary", "NSObject"]}]}
    blob = plistlib.dumps(arch, fmt=plistlib.FMT_BINARY)
    p, con = _db(tmp_path, "applicationState.db", """
CREATE TABLE application_identifier_tab (id INTEGER PRIMARY KEY, application_identifier TEXT UNIQUE);
CREATE TABLE key_tab (id INTEGER PRIMARY KEY, key TEXT UNIQUE);
CREATE TABLE kvs (id INTEGER PRIMARY KEY, application_identifier INTEGER, key INTEGER, value BLOB);""")
    con.execute("INSERT INTO application_identifier_tab VALUES (1, 'com.example.demo')")
    con.execute("INSERT INTO key_tab VALUES (1, 'compatibilityInfo')")
    con.execute("INSERT INTO kvs (application_identifier, key, value) VALUES (1, 1, ?)", (blob,))
    con.commit()
    arts, _, meta = _run(con, "applicationState.db")
    _check_common(arts)
    d = arts[0]["data"]
    assert arts[0]["type"] == "phone.app" and d["bundle_id"] == "com.example.demo"
    assert d["sandbox_path"].endswith("/BBBB") and d["installed"] is True


def test_datausage_and_accounts(tmp_path):
    p, con = _db(tmp_path, "DataUsage.sqlite", """
CREATE TABLE ZPROCESS (Z_PK INTEGER PRIMARY KEY, ZFIRSTTIMESTAMP TIMESTAMP, ZTIMESTAMP TIMESTAMP,
  ZBUNDLENAME VARCHAR, ZPROCNAME VARCHAR);
CREATE TABLE ZLIVEUSAGE (Z_PK INTEGER PRIMARY KEY, ZKIND INTEGER, ZHASPROCESS INTEGER, ZTIMESTAMP TIMESTAMP,
  ZWIFIIN FLOAT, ZWIFIOUT FLOAT, ZWWANIN FLOAT, ZWWANOUT FLOAT);""")
    con.execute("INSERT INTO ZPROCESS VALUES (1, ?, ?, 'com.example.vpn', 'DemoVPN')", (T0, T0 + 9))
    con.execute("INSERT INTO ZLIVEUSAGE VALUES (1, 0, 1, ?, 100, 200, 300, 400)", (T0,))
    con.execute("INSERT INTO ZLIVEUSAGE VALUES (2, 257, 1, ?, 1, 1, 1, 1)", (T0,))
    con.commit()
    arts, _, _ = _run(con, "DataUsage.sqlite")
    _check_common(arts)
    assert len(arts) == 1 and arts[0]["data"]["cellular_out_bytes"] == 400 and "1000 bytes" in arts[0]["title"]

    p, con = _db(tmp_path, "Accounts3.sqlite", """
CREATE TABLE ZACCOUNTTYPE (Z_PK INTEGER PRIMARY KEY, ZACCOUNTTYPEDESCRIPTION VARCHAR, ZIDENTIFIER VARCHAR);
CREATE TABLE ZACCOUNT (Z_PK INTEGER PRIMARY KEY, ZACTIVE INTEGER, ZAUTHENTICATED INTEGER, ZACCOUNTTYPE INTEGER,
  ZDATE TIMESTAMP, ZACCOUNTDESCRIPTION VARCHAR, ZIDENTIFIER VARCHAR, ZOWNINGBUNDLEID VARCHAR, ZUSERNAME VARCHAR);""")
    con.execute("INSERT INTO ZACCOUNTTYPE VALUES (1, 'iCloud', 'com.apple.account.AppleAccount')")
    con.execute("INSERT INTO ZACCOUNT VALUES (1, 1, 1, 1, ?, 'iCloud', 'ID1', NULL, 'owner@example.com')", (T0,))
    con.commit()
    arts, _, _ = _run(con, "Accounts3.sqlite")
    _check_common(arts)
    assert arts[0]["type"] == "phone.account" and arts[0]["data"]["username"] == "owner@example.com"
    assert arts[0]["ts"] == U0


# ====================================================================== Wi-Fi plists
def test_wifi_known_networks_plist():
    when = _dt.datetime(2023, 3, 8, 20, 26, 40)
    p = {"wifi.network.ssid.DemoNet": {"SSID": b"DemoNet", "AddedAt": when - _dt.timedelta(days=1),
                                       "JoinedByUserAt": when, "Hidden": False, "SupportedSecurityTypes": 2,
                                       "__OSSpecific__": {"BSSID": "a:b:c:d:e:f", "networkUsage": 1.0},
                                       "BSSList": [{"BSSID": "0a:0b:0c:0d:0e:0f", "LastAssociatedAt": when,
                                                    "Channel": 6}]}}
    buf = plistlib.dumps(p, fmt=plistlib.FMT_BINARY)
    arts, _, meta = _runf(buf, name="com.apple.wifi.known-networks.plist")
    _check_common(arts)
    a = arts[0]
    assert a["type"] == "phone.wifi" and a["data"]["ssid"] == "DemoNet" and a["data"]["bssid"] == "0a:0b:0c:0d:0e:0f"
    assert a["ts"] == U0 and a["data"]["ts_field"] == "last_joined"
    legacy = {"List of known networks": [{"SSID_STR": "OldNet", "BSSID": "1:2:3:4:5:6", "lastJoined": when}]}
    arts, _, _ = _runf(plistlib.dumps(legacy), name="com.apple.wifi.plist")
    assert arts[0]["data"]["ssid"] == "OldNet" and arts[0]["data"]["plist_format"] == "com.apple.wifi"


def test_unrelated_plist_not_claimed():
    buf = plistlib.dumps({"hello": "world"}, fmt=plistlib.FMT_BINARY)
    assert _runf(buf, name="Info.plist") is None


def test_decoders_tolerate_missing_columns(tmp_path):
    """Minimal schemas (only the matching signature) must not raise."""
    for name, script in [
        ("a", "CREATE TABLE ZCALLRECORD (Z_PK INTEGER PRIMARY KEY, ZDATE TIMESTAMP, ZADDRESS BLOB);"
              "INSERT INTO ZCALLRECORD VALUES (1, 700000000, 'x');"),
        ("b", "CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY); CREATE TABLE ZWACHATSESSION (Z_PK INTEGER "
              "PRIMARY KEY); INSERT INTO ZWAMESSAGE VALUES (1);"),
        ("c", "CREATE TABLE ZOBJECT (Z_PK INTEGER PRIMARY KEY, ZSTREAMNAME VARCHAR); CREATE TABLE ZSOURCE (Z_PK "
              "INTEGER PRIMARY KEY); CREATE TABLE ZSTRUCTUREDMETADATA (Z_PK INTEGER PRIMARY KEY);"
              "INSERT INTO ZOBJECT VALUES (1, '/app/inFocus');"),
        ("d", "CREATE TABLE ZICCLOUDSYNCINGOBJECT (Z_PK INTEGER PRIMARY KEY); CREATE TABLE ZICNOTEDATA (Z_PK "
              "INTEGER PRIMARY KEY, ZNOTE INTEGER, ZDATA BLOB); INSERT INTO ZICNOTEDATA VALUES (1, 1, x'00');"),
        ("e", "CREATE TABLE ZRTLEARNEDVISITMO (Z_PK INTEGER PRIMARY KEY);"),
    ]:
        p, con = _db(tmp_path, f"{name}.sqlite", script)
        r = _run(con)
        assert r is None or "decoder_error" not in r[2], (name, r and r[2])


def test_biome_via_analyse_file_hook():
    """SEGB file through analyse(): the file-level hook hands it to the Biome decoder with the logical path."""
    buf = _segb_v2([(1, T0, _infocus("com.example.chat", 1, T0))])

    def op():
        return io.BytesIO(buf)
    path = "/private/var/mobile/Library/Biome/streams/restricted/App.InFocus/remote/DEVICE-1/123"
    a = analyse(op, "123", len(buf), sniff(buf[:65536], "123", op), AnalyseOptions(logical_path=path))
    usage = [x for x in a.artifacts if x["type"] == "app.usage"]
    assert len(usage) == 1 and usage[0]["data"]["bundle_id"] == "com.example.chat"
    assert usage[0]["data"]["synced_from_other_device"] is True
    assert a.meta.get("mobile", {}).get("stream") == "App.InFocus"
