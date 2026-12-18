"""OS artifacts - macOS (analyser/extract/parsers/macos): unified logs (log show exports + native tracev3 structure),
FSEvents, launchd / login items / recent items plists, QuarantineEventsV2, TCC.db, Notification Center, and
verification that KnowledgeC / Safari / Messages databases from a Mac are decoded by the shared SQLite decoders.

All inputs are SYNTHETIC, generated here from the documented formats (no real logs, no personal data).
"""
from __future__ import annotations

import datetime as dt
import gzip
import io
import json
import plistlib
import sqlite3
import struct
import uuid

import pytest

from analyser.extract import analyse, sniff
from analyser.extract.model import AnalyseOptions

MAC = 978307200


def ts(s: str) -> float:
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()


def run(name: str, b: bytes, path: str | None = None, **kw):
    ti = sniff(b[:65536], name, lambda: io.BytesIO(b))
    return analyse(lambda: io.BytesIO(b), name, len(b), ti, AnalyseOptions(logical_path=path, **kw))


def by_type(a, t):
    return [x for x in a.artifacts if x["type"] == t]


# ===================================================================== unified log exports
ENTRIES = [
    {"timestamp": "2024-03-05 15:30:00.123456+0530", "eventMessage": "Accepted publickey for mac from 203.0.113.5 "
     "port 51000 ssh2", "processImagePath": "/usr/sbin/sshd", "processID": 812, "subsystem": "",
     "messageType": "Default", "eventType": "logEvent"},
    {"timestamp": "2024-03-05 15:31:00.000000+0530", "eventMessage": "Screen saver started",
     "processImagePath": "/System/Library/CoreServices/loginwindow.app/Contents/MacOS/loginwindow",
     "processID": 150, "subsystem": "com.apple.loginwindow", "category": "default", "messageType": "Info"},
]


@pytest.mark.parametrize("style", ["json", "ndjson"])
def test_unified_log_export_json(style):
    b = json.dumps(ENTRIES, indent=1).encode() if style == "json" else \
        "\n".join(json.dumps(e) for e in ENTRIES).encode()
    a = run("system_logs." + ("json" if style == "json" else "ndjson"), b, "/Exports/system_logs.json")
    logs = by_type(a, "os.log")
    assert len(logs) == 2 and logs[0]["ts"] == ts("2024-03-05 10:00:00") + 0.123456
    assert logs[1]["data"]["subsystem"] == "com.apple.loginwindow" and logs[1]["data"]["process"] == "loginwindow"
    lo = by_type(a, "os.logon")
    assert lo and lo[0]["data"]["user"] == "mac" and lo[0]["data"]["ip"] == "203.0.113.5"
    assert logs[0]["locator"].startswith("mac:ulog:")


def test_unified_log_export_text():
    t = ("Timestamp                       Thread     Type        Activity             PID    TTL  \n"
         "2024-03-05 15:30:00.123456+0530 0x1a2b     Default     0x0                  812    0    sshd: (libpam.2.dylib) "
         "[com.apple.pam:auth] Accepted password for mac from 203.0.113.5 port 1 ssh2\n"
         "2024-03-05 15:31:00.000000+0530 0x1a2c     Info        0x0                  150    0    loginwindow: "
         "Screen saver started\n")
    a = run("log_show.txt", t.encode(), "/Exports/log_show.txt")
    logs = by_type(a, "os.log")
    assert len(logs) == 2 and logs[0]["data"]["process"] == "sshd" and logs[0]["data"]["subsystem"] == "com.apple.pam:auth"
    assert logs[0]["ts"] == ts("2024-03-05 10:00:00") + 0.123456


# ===================================================================== native tracev3 (synthetic, documented layout)
def chunk(tag, sub, data: bytes) -> bytes:
    b = struct.pack("<IIQ", tag, sub, len(data)) + data
    return b + b"\0" * ((-len(b)) % 8)


def build_tracev3(wall: int) -> bytes:
    from analyser.extract.parsers.os_common import lz4_block_compress_literal
    boot = uuid.UUID("0F0E0D0C-0B0A-0908-0706-050403020100")
    hdr = struct.pack("<IIQQIiII", 1, 1, 1_000_000_000, wall, 0, -330, 0, 0)
    hdr += struct.pack("<II", 0x6100, 8) + struct.pack("<Q", 1_000_000_000)
    hdr += struct.pack("<II", 0x6101, 56) + b"\0" * 8 + b"23E224".ljust(16, b"\0") + b"Mac14,2".ljust(32, b"\0")
    hdr += struct.pack("<II", 0x6102, 24) + boot.bytes + struct.pack("<II", 99, 0)
    hdr += struct.pack("<II", 0x6103, 48) + b"/var/db/timezone/zoneinfo/Asia/Kolkata".ljust(48, b"\0")
    uuids = uuid.UUID(int=1).bytes + uuid.UUID(int=2).bytes
    subs = b"com.example.agent\0network\0"
    cat = struct.pack("<HHHHH6xQ", len(uuids), len(uuids) + len(subs), 0, len(uuids) + len(subs), 0, 0) + uuids + subs
    # firehose: one tracepoint 2 s after the header continuous time, with a string argument
    tp_data = b"\x02\x01" + b"\x22\x04\x00\x00\x0b\x00" + b"evil.dylib\0"
    tp = struct.pack("<BBHIQIHH", 0x4, 0x10, 0, 0x1234, 77, 2_000_000_000, 0, len(tp_data)) + tp_data
    tp += b"\0" * ((-len(tp)) % 8)
    fh = struct.pack("<QIBB2xHHHHQ", 101, 7, 0, 0, 16 + len(tp), 0x1000, 0, 0, 1_000_000_000) + tp
    msg = b"USB device attached: SanDisk Cruzer serial 4C53\0"
    sub = b"com.apple.iokit\0"
    sd = struct.pack("<QQQQIHH", 101, 7, 4_000_000_000, 78, 0, 0, 0) + uuid.UUID(int=3).bytes + uuid.UUID(int=4).bytes \
        + struct.pack("<III", 1, len(sub), len(msg)) + sub + msg
    inner = chunk(0x6001, 0, fh) + chunk(0x6004, 0, sd)
    cs = b"bv41" + struct.pack("<II", len(inner), len(lz4_block_compress_literal(inner))) + \
        lz4_block_compress_literal(inner) + b"bv4$"
    return chunk(0x1000, 0x11, hdr) + chunk(0x600B, 0x11, cat) + chunk(0x600D, 0x11, cs)


def test_tracev3_structure():
    wall = int(ts("2024-03-05 10:00:00"))
    a = run("0000000000000001.tracev3", build_tracev3(wall), "/private/var/db/diagnostics/Persist/0000000000000001.tracev3")
    h = a.meta["tracev3_header"]
    assert h["build_version"] == "23E224" and h["hardware_model"] == "Mac14,2"
    assert h["boot_uuid"] == "0F0E0D0C-0B0A-0908-0706-050403020100" and h["timezone_path"].endswith("Asia/Kolkata")
    assert a.meta["tracev3_counts"]["firehose"] == 1 and a.meta["tracev3_counts"]["simpledump"] == 1
    assert "com.example.agent" in a.meta["tracev3_subsystems"]
    sd = by_type(a, "os.log")
    assert len(sd) == 1 and sd[0]["data"]["subsystem"] == "com.apple.iokit"
    assert sd[0]["ts"] == wall + 3 and "approximate" in sd[0]["data"]["ts_basis"]
    assert "evil.dylib" in a.text and "SanDisk" in a.text
    assert a.meta["support_level"] == "partial"


# ===================================================================== FSEvents
def fsevents_page(ver: int, recs) -> bytes:
    body = b""
    for path, eid, flags, node in recs:
        body += path.encode() + b"\0" + struct.pack("<QI", eid, flags)
        if ver >= 2:
            body += struct.pack("<Q", node)
        if ver >= 3:
            body += struct.pack("<I", 0)
    return {1: b"1SLD", 2: b"2SLD", 3: b"3SLD"}[ver] + struct.pack("<II", 0, 12 + len(body)) + body


@pytest.mark.parametrize("ver", [1, 2, 3])
def test_fsevents(ver):
    recs = [("Users/mac/Desktop/secret.docx", 0x1000, 0x01008000 | 0x10000000, 4242),
            ("Users/mac/Desktop/old", 0x1001, 0x02000000 | 0x80000000, 4243)]
    raw = gzip.compress(fsevents_page(ver, recs) + fsevents_page(ver, [("Volumes/USB", 0x1002, 0x00000001, 1)]))
    a = run("0000000000001003", raw, "/.fseventsd/0000000000001003")
    ev = by_type(a, "fs.event")
    assert [x["data"]["path"] for x in ev] == ["/Users/mac/Desktop/secret.docx", "/Users/mac/Desktop/old", "/Volumes/USB"]
    assert set(ev[0]["data"]["flag_names"]) >= {"Created", "ContentModified", "FileEvent"}
    assert "FolderCreated" in ev[1]["data"]["flag_names"] and "Removed" in ev[1]["data"]["flag_names"]
    assert "Mount" in ev[2]["data"]["flag_names"] and ev[0]["ts"] is None
    assert (ev[0]["data"].get("node_id") == 4242) == (ver >= 2)


# ===================================================================== plists
def test_launch_daemon():
    p = plistlib.dumps({"Label": "com.evil.updater", "ProgramArguments": ["/Library/Updater/upd", "--quiet"],
                        "RunAtLoad": True, "KeepAlive": True}, fmt=plistlib.FMT_BINARY)
    a = run("com.evil.updater.plist", p, "/Library/LaunchDaemons/com.evil.updater.plist")
    d = by_type(a, "persistence.autostart")[0]["data"]
    assert d["label"] == "com.evil.updater" and d["command"] == "/Library/Updater/upd --quiet"
    assert d["third_party"] is True and d["mechanism"] == "launchd daemon" and d["run_at_load"] is True
    assert "com.evil.updater" in a.text


def bookmark(components, volume="Macintosh HD") -> bytes:
    data = bytearray(b"\0\0\0\0")   # first u32 = TOC offset (filled later)

    def rec(typ, payload: bytes) -> int:
        off = len(data)
        data.extend(struct.pack("<II", len(payload), typ) + payload)
        data.extend(b"\0" * ((-len(data)) % 4))
        return off
    offs = [rec(0x0101, c.encode()) for c in components]
    arr = rec(0x0601, b"".join(struct.pack("<I", o) for o in offs))
    vol = rec(0x0101, volume.encode())
    created = rec(0x0400, struct.pack(">d", ts("2024-03-01 08:00:00") - MAC))
    toc = len(data)
    entries = [(0x1004, arr), (0x2010, vol), (0x1040, created)]
    data.extend(struct.pack("<IIIII", 12 + 12 * len(entries), 0xFFFFFFFE, 1, 0, len(entries)))
    for k, o in entries:
        data.extend(struct.pack("<III", k, o, 0))
    struct.pack_into("<I", data, 0, toc)
    head = b"book" + struct.pack("<III", 0x30 + len(data), 0x10040000, 0x30) + b"\0" * (0x30 - 16)
    return head + bytes(data)


def keyed(root_obj_builder) -> bytes:
    objs: list = ["$null"]

    def add(o):
        objs.append(o)
        return plistlib.UID(len(objs) - 1)
    root = root_obj_builder(add)
    return plistlib.dumps({"$version": 100000, "$archiver": "NSKeyedArchiver", "$top": {"root": root},
                           "$objects": objs}, fmt=plistlib.FMT_BINARY)


def test_sfl2_recent_items():
    def build(add):
        items = []
        for comps in (["Users", "mac", "Documents", "ledger.xlsx"], ["Volumes", "USB", "plan.pdf"]):
            it = add({"NS.keys": [add("Bookmark"), add("uuid")], "NS.objects": [add(bookmark(comps)), add("U-1")]})
            items.append(it)
        arr = add({"NS.objects": items})
        return add({"NS.keys": [add("items")], "NS.objects": [arr]})
    b = keyed(build)
    a = run("com.apple.LSSharedFileList.RecentDocuments.sfl2", b,
            "/Users/mac/Library/Application Support/com.apple.sharedfilelist/com.apple.LSSharedFileList.RecentDocuments.sfl2")
    r = by_type(a, "user.recent_item")
    assert [x["data"]["path"] for x in r] == ["/Users/mac/Documents/ledger.xlsx", "/Volumes/USB/plan.pdf"]
    assert r[0]["data"]["position"] == 0 and r[0]["data"]["list"] == "RecentDocuments"
    assert r[0]["data"]["volume_name"] == "Macintosh HD" and r[0]["data"]["bookmark_created"] == "2024-03-01T08:00:00Z"


def test_background_items_btm():
    def build(add):
        url = add({"NS.relative": add("file:///Applications/Remote%20Helper.app/"), "NS.base": add("$null")})
        it = add({"NS.keys": [add("name"), add("url"), add("bundleIdentifier")],
                  "NS.objects": [add("Remote Helper"), url, add("com.example.remotehelper")]})
        arr = add({"NS.objects": [it]})
        return add({"NS.keys": [add("itemsByUserIdentifier")], "NS.objects": [arr]})
    a = run("BackgroundItems-v13.btm", keyed(build),
            "/private/var/db/com.apple.backgroundtaskmanagement/BackgroundItems-v13.btm")
    li = by_type(a, "persistence.autostart")
    assert li and li[0]["data"]["name"] == "Remote Helper" and li[0]["data"]["bundle_id"] == "com.example.remotehelper"
    assert li[0]["data"]["target"].startswith("file:///Applications/Remote")


# ===================================================================== SQLite: quarantine, TCC, notifications
def test_quarantine_events(tmp_path):
    p = tmp_path / "q"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE LSQuarantineEvent (LSQuarantineEventIdentifier TEXT PRIMARY KEY NOT NULL, "
                "LSQuarantineTimeStamp REAL, LSQuarantineAgentBundleIdentifier TEXT, LSQuarantineAgentName TEXT, "
                "LSQuarantineDataURLString TEXT, LSQuarantineSenderName TEXT, LSQuarantineSenderAddress TEXT, "
                "LSQuarantineTypeNumber INTEGER, LSQuarantineOriginTitle TEXT, LSQuarantineOriginURLString TEXT, "
                "LSQuarantineOriginAlias BLOB)")
    con.execute("INSERT INTO LSQuarantineEvent VALUES ('E1', ?, 'com.google.Chrome', 'Chrome', "
                "'https://files.example.net/tool.dmg', NULL, NULL, 0, NULL, 'https://forum.example.net/t/1', NULL)",
                (ts("2024-03-05 10:00:00") - MAC,))
    con.commit()
    con.close()
    a = run("com.apple.LaunchServices.QuarantineEventsV2", p.read_bytes(),
            "/Users/mac/Library/Preferences/com.apple.LaunchServices.QuarantineEventsV2")
    d = by_type(a, "web.download")
    assert d[0]["data"]["url"] == "https://files.example.net/tool.dmg" and d[0]["ts"] == ts("2024-03-05 10:00:00")
    assert d[0]["data"]["origin_url"] == "https://forum.example.net/t/1" and d[0]["data"]["quarantine_type"] == "web download"
    assert any(x["type"] == "db.table" for x in a.artifacts)


def test_tcc(tmp_path):
    p = tmp_path / "TCC.db"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE access (service TEXT, client TEXT, client_type INT, auth_value INT, auth_reason INT, "
                "auth_version INT, csreq BLOB, policy_id INT, indirect_object_identifier_type INT, "
                "indirect_object_identifier TEXT, indirect_object_code_identity BLOB, flags INT, last_modified INT)")
    con.execute("INSERT INTO access VALUES ('kTCCServiceScreenCapture', 'com.example.remotehelper', 0, 2, 3, 1, NULL, "
                "NULL, 0, 'UNUSED', NULL, 0, ?)", (int(ts("2024-03-05 10:05:00")),))
    con.commit()
    con.close()
    a = run("TCC.db", p.read_bytes(), "/Library/Application Support/com.apple.TCC/TCC.db")
    x = by_type(a, "privacy.permission")[0]
    assert x["data"]["service_name"] == "ScreenCapture" and x["data"]["state"] == "allowed"
    assert x["data"]["auth_reason"] == "user set" and x["ts"] == ts("2024-03-05 10:05:00")


def test_notification_center(tmp_path):
    p = tmp_path / "db"
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE app (app_id INTEGER PRIMARY KEY, identifier VARCHAR)")
    con.execute("CREATE TABLE record (rec_id INTEGER PRIMARY KEY, app_id INTEGER, uuid BLOB, data BLOB, "
                "request_date REAL, request_last_date REAL, delivered_date REAL, presented Bool, style INTEGER, "
                "snooze_fire_date REAL)")
    con.execute("INSERT INTO app VALUES (1, 'com.apple.MobileSMS')")
    blob = plistlib.dumps({"app": "com.apple.MobileSMS", "req": {"titl": "Unknown sender", "body": "OTP is 482913"}},
                          fmt=plistlib.FMT_BINARY)
    con.execute("INSERT INTO record VALUES (1, 1, ?, ?, ?, NULL, ?, 1, 1, NULL)",
                (uuid.UUID(int=5).bytes, blob, ts("2024-03-05 10:09:59") - MAC, ts("2024-03-05 10:10:00") - MAC))
    con.commit()
    con.close()
    a = run("db", p.read_bytes(), "/private/var/folders/xy/abc/0/com.apple.notificationcenter/db2/db")
    n = by_type(a, "app.notification")[0]
    assert n["data"]["app"] == "com.apple.MobileSMS" and n["data"]["body"] == "OTP is 482913"
    assert n["ts"] == ts("2024-03-05 10:10:00")


# ===================================================================== verify existing shared decoders on Mac DBs
def test_mac_knowledgec_safari_messages_are_decoded(tmp_path):
    # KnowledgeC (Mac: ~/Library/Application Support/Knowledge/knowledgeC.db - same Core Data schema as iOS)
    p = tmp_path / "knowledgeC.db"
    con = sqlite3.connect(p)
    con.executescript("""
        CREATE TABLE ZOBJECT (Z_PK INTEGER PRIMARY KEY, ZSTREAMNAME VARCHAR, ZSTARTDATE TIMESTAMP, ZENDDATE TIMESTAMP,
            ZCREATIONDATE TIMESTAMP, ZSECONDSFROMGMT INTEGER, ZVALUESTRING VARCHAR, ZVALUEINTEGER INTEGER,
            ZVALUEDOUBLE FLOAT, ZUUID VARCHAR, ZSOURCE INTEGER, ZSTRUCTUREDMETADATA INTEGER);
        CREATE TABLE ZSOURCE (Z_PK INTEGER PRIMARY KEY, ZDEVICEID VARCHAR, ZBUNDLEID VARCHAR);
        CREATE TABLE ZSTRUCTUREDMETADATA (Z_PK INTEGER PRIMARY KEY);
    """)
    con.execute("INSERT INTO ZOBJECT VALUES (1, '/app/inFocus', ?, ?, ?, 19800, 'com.apple.Terminal', NULL, NULL, "
                "'u1', NULL, NULL)", (ts("2024-03-05 10:00:00") - MAC, ts("2024-03-05 10:10:00") - MAC,
                                      ts("2024-03-05 10:10:00") - MAC))
    con.commit()
    con.close()
    a = run("knowledgeC.db", p.read_bytes(), "/Users/mac/Library/Application Support/Knowledge/knowledgeC.db")
    assert any(x["type"] == "app.usage" for x in a.artifacts)
    # Safari History.db
    p = tmp_path / "History.db"
    con = sqlite3.connect(p)
    con.executescript("""
        CREATE TABLE history_items (id INTEGER PRIMARY KEY, url TEXT, domain_expansion TEXT, visit_count INTEGER);
        CREATE TABLE history_visits (id INTEGER PRIMARY KEY, history_item INTEGER, visit_time REAL, title TEXT);
    """)
    con.execute("INSERT INTO history_items VALUES (1, 'https://example.org/', 'example', 1)")
    con.execute("INSERT INTO history_visits VALUES (1, 1, ?, 'Example')", (ts("2024-03-05 10:00:00") - MAC,))
    con.commit()
    con.close()
    a = run("History.db", p.read_bytes(), "/Users/mac/Library/Safari/History.db")
    assert any(x["type"] == "web.visit" for x in a.artifacts)
    # Messages chat.db
    p = tmp_path / "chat.db"
    con = sqlite3.connect(p)
    con.executescript("""
        CREATE TABLE handle (ROWID INTEGER PRIMARY KEY, id TEXT, service TEXT);
        CREATE TABLE chat (ROWID INTEGER PRIMARY KEY, chat_identifier TEXT);
        CREATE TABLE message (ROWID INTEGER PRIMARY KEY, text TEXT, handle_id INTEGER, date INTEGER, is_from_me INTEGER,
            service TEXT);
        CREATE TABLE chat_message_join (chat_id INTEGER, message_id INTEGER);
    """)
    con.execute("INSERT INTO handle VALUES (1, '+919800000001', 'iMessage')")
    con.execute("INSERT INTO chat VALUES (1, '+919800000001')")
    con.execute("INSERT INTO message VALUES (1, 'meet at 5', 1, ?, 0, 'iMessage')",
                (int((ts("2024-03-05 10:00:00") - MAC) * 1e9),))
    con.execute("INSERT INTO chat_message_join VALUES (1, 1)")
    con.commit()
    con.close()
    a = run("chat.db", p.read_bytes(), "/Users/mac/Library/Messages/chat.db")
    assert any(x["type"] == "chat.message" and "meet at 5" in json.dumps(x) for x in a.artifacts)
