"""Mobile remote-access decoders (analyser/extract/parsers/mobile/{_remote,android/remote_apps,ios/remote_apps}.py)
on SYNTHETIC app data built here in the documented formats: AnyDesk trace / connection_trace / system.conf,
TeamViewer log + Connections_incoming.txt, RustDesk log / TOML / peer file, shared_prefs, a generic app log,
AirDroid-like transfer DB (heuristic), settings_secure.xml (text + ABX), appops.xml, iOS preference plist / container
logs / DB, and the derivation from packages / usage / notification / KnowledgeC artifacts. No real data."""
from __future__ import annotations

import io
import plistlib
import sqlite3
import xml.etree.ElementTree as ET

from analyser.extract import AnalyseOptions, analyse, sniff
from analyser.extract.parsers import mobile
from analyser.extract.parsers.mobile.android import _abx
from analyser.extract.parsers.mobile.android import remote_apps as AR
from analyser.extract.parsers.mobile.ios import remote_apps as IR

AD = "/data/data/com.anydesk.anydeskandroid/files"
TV = "/storage/emulated/0/Android/data/com.teamviewer.quicksupport.market/files"
RD = "/data/data/com.carriez.flutter_hbb/app_flutter"
IOS = "/private/var/mobile/Containers/Data/Application/0A1B2C3D-0000-4000-8000-000000000001"


def _file(data: bytes, name: str, path: str | None = None):
    op = lambda: io.BytesIO(data)  # noqa: E731
    return mobile.run_file(op, data[:65536], len(data), 100000, mobile.Ctx(name=name, path=path))


def _db(tmp_path, name, path, script):
    p = str(tmp_path / name)
    con = sqlite3.connect(p)
    con.executescript(script)
    con.commit()
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    r = mobile.run_sqlite(con, tables, 100000, mobile.Ctx(name=name, path=path))
    con.close()
    return r


def _types(arts, t):
    return [a for a in arts if a["type"] == t]


AD_TRACE = """\
   info 2025-03-10 05:00:01.100       main   1201   1201                   app.main - AnyDesk Android 7.1.2 started
   info 2025-03-10 05:00:02.000       main   1201   1210                anynet.relay - Client-ID: 987654321 (FPR: 0a1b).
   info 2025-03-10 05:10:00.500       back   1201   1220        app.backend_session - Incoming session request: SUPPORT-DESK (123456789)
   info 2025-03-10 05:10:01.000       back   1201   1220          anynet.any_socket - Logged in from 203.0.113.7:50123 on relay 1a2b3c4d.
   info 2025-03-10 05:10:05.000       back   1201   1220        app.backend_session - Accepting from 123456789 (SUPPORT-DESK).
   info 2025-03-10 05:10:05.200       back   1201   1220        app.backend_session - Remote OS: Windows, Remote version: 8.0.8
   info 2025-03-10 05:12:00.000       back   1201   1230          app.file_transfer - Receiving file 'loan_form.apk' (size 2048)
   info 2025-03-10 05:13:00.000       back   1201   1230          app.file_transfer - Sending file '/sdcard/DCIM/aadhaar.jpg' finished
   info 2025-03-10 05:30:00.000       back   1201   1220        app.backend_session - Session stopped (user closed).
"""


def test_anydesk_trace_sessions_and_transfers():
    arts, _, meta = _file(AD_TRACE.encode(), "ad.trace", f"{AD}/ad.trace")
    assert meta["decoder"] == "mobile:android:android_remote_apps" and meta["package"] == "com.anydesk.anydeskandroid"
    s = _types(arts, "remote.session")
    assert len(s) == 1
    d = s[0]["data"]
    assert d["direction"] == "incoming" and d["remote_id"] == "123456789" and d["remote_name"] == "SUPPORT-DESK"
    assert d["remote_ip"] == "203.0.113.7" and d["remote_port"] == 50123 and d["auth"] == "accepted_by_user"
    assert d["start_ts"] == "2025-03-10T05:10:00Z" and d["end_ts"] == "2025-03-10T05:30:00Z" and d["duration_s"] > 1190
    assert d["platform"] == "android" and d["app"] == "AnyDesk" and d["source"] == "log"
    assert d["time_basis"] == "utc" and "verify" in d["time_basis_assumed"] and d["local_id"] == "987654321"
    assert s[0]["locator"].startswith("remote:anydesk:ad.trace:")
    ft = _types(arts, "remote.file_transfer")
    assert [f["data"]["direction"] for f in ft] == ["to_this_device", "from_this_device"]
    assert ft[0]["data"]["file_name"] == "loan_form.apk" and ft[1]["data"]["file_name"] == "aadhaar.jpg"
    assert ft[1]["data"]["status"] == "completed" and ft[0]["data"]["session_key"] == d["session_key"]
    assert ft[0]["data"]["inferred"] is False and "raw_line" in ft[0]["data"]
    tools = _types(arts, "remote.tool")
    assert tools and tools[0]["data"]["local_id"] == "987654321" and tools[0]["data"]["app_version"] == "7.1.2"


def test_anydesk_trace_not_claimed_outside_mobile_paths():
    # a Windows ad.trace must stay with the Windows parser
    assert _file(AD_TRACE.encode(), "ad.trace", "C:/Users/a/AppData/Roaming/AnyDesk/ad.trace") is None
    assert _file(AD_TRACE.encode(), "ad.trace", None) is None


def test_anydesk_connection_trace_and_config():
    data = ("Incoming    2025-03-10, 05:10    User      123456789    987654321\n"
            "Incoming    2025-03-11, 06:00    REJECTED  555666777    987654321\n"
            "Outgoing    2025-03-12, 07:15    Passwd    111222333    987654321\n").encode()
    arts, _, _ = _file(data, "connection_trace.txt", f"{AD}/connection_trace.txt")
    assert [a["data"]["direction"] for a in arts] == ["incoming", "incoming", "outgoing"]
    assert arts[0]["data"]["auth"] == "accepted_by_user" and arts[1]["data"]["status"] == "rejected"
    assert arts[2]["data"]["auth"] == "password" and arts[0]["data"]["start_ts"] == "2025-03-10T05:10:00Z"
    conf = b"ad.anynet.id=987654321\nad.anynet.alias=victim-phone@ad\nad.anynet.pwd_hash=abcdef0123\n" \
           b"ad.anynet.pwd_salt=99\nad.ui.theme=dark\n"
    arts, _, _ = _file(conf, "system.conf", f"{AD}/system.conf")
    d = arts[0]["data"]
    assert d["local_id"] == "987654321" and d["alias"] == "victim-phone@ad" and d["unattended_password_set"] is True
    assert "abcdef0123" not in str(arts) and d["config"]["ad.anynet.pwd_hash"] == "(set)"


TV_LOG = """\
TeamViewer QuickSupport Version: 15.40.1
2025/03/10 10:40:00.123  4321  4400 S0   My ID: 1234567890
2025/03/10 10:41:00.000  4321  4400 S0   Incoming connection from partner 9876543210
2025/03/10 10:41:01.000  4321  4400 S0   UDPv4: punch received a=198.51.100.9:5938: (*)
2025/03/10 10:41:02.000  4321  4400 S0   CParticipantManager::AddParticipant: [9876543210,-12345] type=3 name=Bank Helpdesk
2025/03/10 10:45:00.000  4321  4401 S0   Write file /storage/emulated/0/Download/upi_update.apk
2025/03/10 10:46:00.000  4321  4401 S0   Send file /storage/emulated/0/DCIM/pan.jpg
2025/03/10 11:00:00.000  4321  4400 S0   Session ended
"""


def test_teamviewer_log_local_time():
    arts, _, meta = _file(TV_LOG.encode(), "TVQSLog.log", f"{TV}/TVQSLog.log")
    s = _types(arts, "remote.session")[0]["data"]
    assert s["direction"] == "incoming" and s["remote_id"] == "9876543210" and s["remote_name"] == "Bank Helpdesk"
    assert s["remote_ip"] == "198.51.100.9" and s["time_basis"] == "local_unknown"
    assert s["ts_local"] == "2025-03-10T10:41:00" and s["duration_s"] == 1140.0
    ft = _types(arts, "remote.file_transfer")
    assert ft[0]["data"]["direction"] == "to_this_device" and ft[0]["data"]["file_name"] == "upi_update.apk"
    assert ft[0]["data"]["dst_path"].endswith("upi_update.apk")
    assert ft[1]["data"]["direction"] == "from_this_device" and ft[1]["data"]["src_path"].endswith("pan.jpg")
    t = _types(arts, "remote.tool")[0]["data"]
    assert t["local_id"] == "1234567890" and t["app_version"] == "15.40.1"


def test_teamviewer_connections_list():
    data = b"9876543210\tBank Helpdesk\t10-03-2025 05:11:00\t10-03-2025 05:30:00\tu0_a123\tRemoteControl\t{guid-1}\n"
    arts, _, _ = _file(data, "Connections_incoming.txt", f"{TV}/Connections_incoming.txt")
    d = arts[0]["data"]
    assert d["direction"] == "incoming" and d["remote_name"] == "Bank Helpdesk" and d["duration_s"] == 1140
    assert d["start_ts"] == "2025-03-10T05:11:00Z" and d["session_type"] == "remotecontrol"


RD_LOG = """\
[2025-03-10 16:40:00.123456 +05:30] INFO [src/server.rs:100] rustdesk server started, id 444555666
[2025-03-10 16:41:00.000000 +05:30] INFO [src/server/connection.rs:200] #1 Connection opened from 192.0.2.44:40000.
[2025-03-10 16:41:05.000000 +05:30] INFO [src/server/connection.rs:300] Login from peer_id: 777888999
[2025-03-10 16:42:00.000000 +05:30] INFO [libs/hbb_common/src/fs.rs:50] receive file path: "/storage/emulated/0/Download/kyc.pdf" done
[2025-03-10 16:50:00.000000 +05:30] INFO [src/server/connection.rs:400] #1 Connection closed: peer close
"""


def test_rustdesk_log_with_offset_is_utc():
    arts, _, _ = _file(RD_LOG.encode(), "rustdesk_rCURRENT.log", f"{RD}/log/rustdesk_rCURRENT.log")
    s = _types(arts, "remote.session")[0]["data"]
    assert s["remote_ip"] == "192.0.2.44" and s["remote_id"] == "777888999" and s["time_basis"] == "utc"
    assert s["start_ts"] == "2025-03-10T11:11:00Z" and s["duration_s"] == 540
    ft = _types(arts, "remote.file_transfer")[0]["data"]
    assert ft["direction"] == "to_this_device" and ft["file_name"] == "kyc.pdf" and ft["status"] == "completed"


def test_rustdesk_toml_and_peer():
    arts, _, _ = _file(b"id = '444555666'\npassword = '00abcdef'\nsalt = 'xyz'\n[options]\n"
                       b"custom-rendezvous-server = 'rs.example.net'\n", "RustDesk.toml", f"{RD}/config/RustDesk.toml")
    d = arts[0]["data"]
    assert d["local_id"] == "444555666" and d["permanent_password_set"] is True
    assert d["rendezvous_server"] == "rs.example.net" and "00abcdef" not in str(arts)
    arts, _, _ = _file(b"password = [1,2]\n[info]\nusername = 'ops'\nhostname = 'HOST-1'\nplatform = 'Windows'\n",
                       "777888999.toml", f"{RD}/config/peers/777888999.toml")
    d = arts[0]["data"]
    assert d["fact"] == "known_peer" and d["remote_id"] == "777888999" and d["remote_hostname"] == "HOST-1"


def test_shared_prefs_and_generic_log():
    prefs = (b"<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n<map>\n"
             b"<string name=\"device_id\">AD-42</string>\n<boolean name=\"unattended_access\" value=\"true\" />\n"
             b"<string name=\"account_password\">hunter2</string>\n<int name=\"theme\" value=\"1\" />\n</map>\n")
    arts, _, _ = _file(prefs, "prefs.xml", "/data/data/com.sand.airdroid/shared_prefs/prefs.xml")
    c = arts[0]["data"]["config"]
    assert c["device_id"] == "AD-42" and c["unattended_access"] == "true" and c["account_password"] == "(set)"
    assert "hunter2" not in str(arts) and "theme" not in c and arts[0]["data"]["app"] == "AirDroid"
    log = b"2025-03-10 10:00:00 boot\n2025-03-10 10:05:00 remote control session start id=7\nnoise\n"
    arts, _, _ = _file(log, "airdroid.log", "/data/data/com.sand.airdroid/files/airdroid.log")
    d = arts[0]["data"]
    assert arts[0]["type"] == "remote.tool" and d["fact"] == "app_log" and len(d["keyword_lines"]) == 1
    assert d["time_basis"] == "local_unknown" and not _types(arts, "remote.session")
    # media inside the app folder is not claimed
    assert _file(b"\x89PNG\r\n\x1a\n\x00\x00\x00", "x.png", "/data/data/com.sand.airdroid/files/x.png") is None


def test_generic_transfer_db_is_marked_inferred(tmp_path):
    arts, _, meta = _db(tmp_path, "transfer.db", "/data/data/com.sand.airdroid/databases/transfer.db", """
        CREATE TABLE transfer_record (id INTEGER PRIMARY KEY, file_name TEXT, path TEXT, size INTEGER,
                                      create_time INTEGER, is_send INTEGER, status INTEGER);
        INSERT INTO transfer_record VALUES (1,'statement.pdf','/sdcard/AirDroid/upload/statement.pdf',5000,
                                            1741600000000,0,1);
        CREATE TABLE settings (k TEXT, v TEXT);""")
    ft = arts[0]["data"]
    assert arts[0]["type"] == "remote.file_transfer" and ft["inferred"] is True and "heuristic" in ft["inference_rule"]
    assert ft["file_name"] == "statement.pdf" and ft["size"] == 5000 and ft["direction"] == "unknown"
    assert ft["direction_raw"] == 0 and ft["ts"] == "2025-03-10T09:46:40Z"
    assert meta["tables_mapped"]["transfer_record"]["file_name"] == "file_name"
    # same schema outside a remote app folder: not claimed
    assert _db(tmp_path, "t2.db", "/data/data/com.example.notes/databases/t2.db",
               "CREATE TABLE transfer_record (file_name TEXT, size INTEGER);") is None


SETTINGS = (b"<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n<settings version=\"213\">\n"
            b"<setting id=\"1\" name=\"enabled_accessibility_services\" value=\"com.anydesk.anydeskandroid/"
            b"com.anydesk.anydeskandroid.AccService:com.example.reader/.Svc\" package=\"com.android.settings\" />\n"
            b"<setting id=\"2\" name=\"accessibility_enabled\" value=\"1\" package=\"android\" />\n</settings>\n")


def test_settings_secure_accessibility_text_and_abx():
    for data in (SETTINGS, _abx.write(ET.fromstring(SETTINGS.split(b"\n", 1)[1]))):
        arts, _, _ = _file(data, "settings_secure.xml", "/data/system/users/0/settings_secure.xml")
        assert len(arts) == 1
        d = arts[0]["data"]
        assert d["fact"] == "accessibility_service_enabled" and d["package"] == "com.anydesk.anydeskandroid"
        assert d["accessibility_enabled"] == "1" and d["setting_last_written_by"] == "com.android.settings"
    clean = SETTINGS.replace(b"com.anydesk.anydeskandroid/com.anydesk.anydeskandroid.AccService:", b"")
    assert _file(clean, "settings_secure.xml", "/data/system/users/0/settings_secure.xml") is None


def test_appops_project_media_session():
    xml = (b"<?xml version='1.0' encoding='utf-8' standalone='yes' ?>\n<app-ops v=\"1\">\n"
           b"<pkg n=\"com.teamviewer.quicksupport.market\"><uid n=\"10234\" p=\"false\">"
           b"<op n=\"46\" m=\"0\"><st n=\"429496729601\" t=\"1741600000000\" d=\"600000\" /></op>"
           b"<op n=\"24\" m=\"0\" />"
           b"<op n=\"0\"><st n=\"1\" t=\"1741600000000\" /></op></uid></pkg>\n"
           b"<pkg n=\"com.example.game\"><uid n=\"10111\" p=\"false\"><op n=\"46\"><st n=\"1\" t=\"1741600000000\" />"
           b"</op></uid></pkg>\n</app-ops>\n")
    arts, _, _ = _file(xml, "appops.xml", "/data/system/appops.xml")
    t = _types(arts, "remote.tool")[0]["data"]
    assert t["package"] == "com.teamviewer.quicksupport.market" and set(t["ops"]) == {"PROJECT_MEDIA",
                                                                                      "SYSTEM_ALERT_WINDOW"}
    assert t["ops"]["PROJECT_MEDIA"]["mode"] == "allowed"
    s = _types(arts, "remote.session")
    assert len(s) == 1 and s[0]["data"]["inferred"] is True and s[0]["data"]["session_type"] == "view"
    assert s[0]["data"]["duration_s"] == 600 and s[0]["data"]["start_ts"] == "2025-03-10T09:46:40Z"
    assert "com.example.game" not in str(arts)


def test_ios_preferences_plist_and_container_log(tmp_path):
    pl = plistlib.dumps({"ClientID": "1112223334", "LastConnectedPartner": "9876543210", "Password": "x",
                         "Volume": 3})
    arts, _, meta = _file(pl, "com.teamviewer.quicksupport.plist",
                          f"{IOS}/Library/Preferences/com.teamviewer.quicksupport.plist")
    c = arts[0]["data"]["config"]
    assert meta["decoder"] == "mobile:ios:ios_remote_apps" and arts[0]["data"]["platform"] == "ios"
    assert c["ClientID"] == "1112223334" and c["LastConnectedPartner"] == "9876543210" and c["Password"] == "(set)"
    # AnyDesk trace inside a UUID container: attributed by its line signature
    arts, _, _ = _file(AD_TRACE.encode(), "ad.trace", f"{IOS}/Library/Caches/ad.trace")
    assert _types(arts, "remote.session")[0]["data"]["platform"] == "ios"
    # an unrelated plist in a container is not claimed
    assert _file(plistlib.dumps({"a": 1}), "com.example.app.plist",
                 f"{IOS}/Library/Preferences/com.example.app.plist") is None
    arts, _, _ = _db(tmp_path, "files.sqlite", "/private/var/mobile/Containers/Data/Application/AppDomain-"
                                               "com.anydesk.anydeskios/Documents/files.sqlite",
                     "CREATE TABLE file_history (name TEXT, path TEXT, size INTEGER, timestamp INTEGER);"
                     "INSERT INTO file_history VALUES ('a.pdf','/x/a.pdf',10,1741600000);")
    assert arts[0]["data"]["platform"] == "ios" and arts[0]["data"]["inferred"] is True


def test_derive_indicators_from_case_artifacts():
    arts = [
        {"type": "phone.app", "ts": 1741590000.0, "locator": "mobile:android:packages:packages.xml:x",
         "data": {"platform": "android", "package": "com.anydesk.anydeskandroid", "first_install":
                  "2025-03-10T07:00:00Z", "installer": "com.android.vending"}},
        {"type": "app.usage", "ts": 1741600000.0, "locator": "mobile:android:usagestats:a",
         "data": {"platform": "android", "package": "com.anydesk.anydeskandroid", "event": "activity resumed"}},
        {"type": "app.notification", "ts": 1741600100.0, "locator": "mobile:android:notifications:n1",
         "data": {"platform": "android", "package": "com.anydesk.anydeskandroid",
                  "notification_title": "AnyDesk", "text": "Session active - SUPPORT-DESK is viewing your screen",
                  "time_basis": "utc"}},
        {"type": "app.notification", "ts": 1741600200.0, "locator": "mobile:android:notifications:n2",
         "data": {"platform": "android", "package": "com.whatsapp", "text": "session"}},
        {"type": "app.usage", "ts": 1741600300.0, "locator": "mobile:ios:knowledgec:k1",
         "data": {"platform": "ios", "bundle_id": "com.teamviewer.quicksupport", "usage_kind": "in_focus"}},
        {"type": "phone.event", "ts": 1741600400.0, "locator": "mobile:ios:knowledgec:k2",
         "data": {"platform": "ios", "stream": "/screenRecording/broadcast", "event_kind": "knowledgec"}},
    ]
    out = AR.derive_indicators(arts)
    assert out == IR.derive_indicators(list(reversed(arts)))          # deterministic, order-independent
    tools = {(a["data"]["app"], a["data"].get("fact")) for a in out if a["type"] == "remote.tool"}
    assert ("AnyDesk", "installed") in tools and ("TeamViewer", "app_activity") in tools
    assert ("Screen broadcast / recording", "screen_broadcast_record") in tools
    ad = next(a for a in out if a["type"] == "remote.tool" and a["data"]["app"] == "AnyDesk")["data"]
    assert ad["install_records"][0]["first_install"] == "2025-03-10T07:00:00Z" and ad["usage_records"] == 1
    s = [a for a in out if a["type"] == "remote.session"]
    assert len(s) == 1 and s[0]["data"]["inferred"] is True and "viewing your screen" in s[0]["data"]["notification_text"]
    assert not any(a["data"].get("package") == "com.whatsapp" for a in out)


def test_path_patterns_and_through_analyse():
    pats = AR.PATH_PATTERNS + IR.PATH_PATTERNS
    assert all(p["platform"] in ("android", "ios") and p["glob"] for p in pats)
    assert any("com.anydesk.anydeskandroid" in p["glob"] for p in AR.PATH_PATTERNS)
    assert any("settings_secure.xml" in p["glob"] for p in AR.PATH_PATTERNS)
    assert any("KnowledgeC" in p["glob"] for p in IR.PATH_PATTERNS)
    data = TV_LOG.encode()
    op = lambda: io.BytesIO(data)  # noqa: E731
    opts = AnalyseOptions()
    opts.logical_path = f"{TV}/TVQSLog.log"
    a = analyse(op, "TVQSLog.log", len(data), sniff(data[:65536], "TVQSLog.log", op), opts)
    assert any(x["type"] == "remote.session" for x in a.artifacts)
    assert "Write file" in (a.text or "")     # the generic extraction still indexes the log text
