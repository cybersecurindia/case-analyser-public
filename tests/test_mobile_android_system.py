"""Android system artifacts (analyser/extract/parsers/mobile/android/system.py) on SYNTHETIC fixtures: accounts DBs,
packages.xml (text + ABX), packages.list, WifiConfigStore.xml (text + ABX), wpa_supplicant.conf, usage stats (XML,
protobuf v1, obfuscated v2), notification history protobuf, bt_config.conf."""
from __future__ import annotations

import io
import sqlite3
import xml.etree.ElementTree as ET

from analyser.extract import AnalyseOptions, analyse, sniff
from analyser.extract.parsers import mobile
from analyser.extract.parsers.mobile.android import _abx
from analyser.extract.parsers.socials import protobuf as PB

T0 = 1710000000000


def _file(data: bytes, name: str, path: str | None = None):
    op = lambda: io.BytesIO(data)  # noqa: E731
    return mobile.run_file(op, data[:65536], len(data), 100000, mobile.Ctx(name=name, path=path))


def _sql(tmp_path, name, script, inserts):
    p = str(tmp_path / name)
    con = sqlite3.connect(p)
    con.executescript(script)
    for q, a in inserts:
        con.execute(q, a)
    con.commit()
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    r = mobile.run_sqlite(con, tables, 100000, mobile.Ctx(name=name))
    con.close()
    return r


def test_accounts_ce_and_de(tmp_path):
    arts, _, meta = _sql(tmp_path, "accounts_ce.db", """
        CREATE TABLE accounts (_id INTEGER PRIMARY KEY, name TEXT, type TEXT, password TEXT);
        CREATE TABLE authtokens (_id INTEGER PRIMARY KEY, accounts_id INTEGER, type TEXT, authtoken TEXT);
        CREATE TABLE extras (_id INTEGER PRIMARY KEY, accounts_id INTEGER, key TEXT, value TEXT);""",
        [("INSERT INTO accounts VALUES (1,'user@example.com','com.google','tok')", ()),
         ("INSERT INTO accounts VALUES (2,'+919000000001','com.whatsapp',NULL)", ()),
         ("INSERT INTO authtokens VALUES (1,1,'SID','secret')", ()),
         ("INSERT INTO extras VALUES (1,1,'GoogleUserId','123')", ())])
    assert meta["accounts"] == 2
    g = arts[0]["data"]
    assert g["service"] == "Google" and g["authtoken_types"] == ["SID"] and g["password_or_token_stored"] is True
    assert "secret" not in str(arts) and "tok'" not in str(arts)
    assert arts[1]["data"]["service"] == "WhatsApp" and arts[0]["type"] == "phone.account"
    arts, _, _ = _sql(tmp_path, "accounts_de.db", """
        CREATE TABLE accounts (_id INTEGER PRIMARY KEY, name TEXT, type TEXT, previous_name TEXT,
                               last_password_entry_time_millis_epoch INTEGER);
        CREATE TABLE debug_table (_id INTEGER PRIMARY KEY, action_type TEXT, time TEXT, caller_uid INTEGER,
                                  table_name TEXT, primary_key INTEGER);""",
        [("INSERT INTO accounts VALUES (1,'user@example.com','com.google',NULL,?)", (T0,)),
         ("INSERT INTO debug_table VALUES (1,'action_account_add','2024-03-09 21:30:00',1000,'accounts',1)", ())])
    assert arts[0]["ts"] == T0 / 1000 and arts[0]["data"]["time_basis"] == "utc"
    assert arts[1]["type"] == "phone.event" and arts[1]["data"]["event"] == "action_account_add"


PACKAGES_XML = """<?xml version='1.0' encoding='utf-8' standalone='yes' ?>
<packages>
  <version sdkVersion="33" databaseVersion="3" />
  <package name="com.whatsapp" codePath="/data/app/~~x/com.whatsapp-1" publicFlags="0" privateFlags="0"
           ft="18e23f14c00" it="18e23f14c00" ut="18e23f15c00" version="231000" userId="10150"
           installer="com.android.vending" installInitiator="com.android.vending">
    <perms><item name="android.permission.INTERNET" granted="true" flags="0" />
           <item name="android.permission.READ_CONTACTS" granted="false" flags="0" /></perms>
  </package>
  <package name="com.android.settings" codePath="/system/priv-app/Settings" publicFlags="1" ft="18e23f14c00"
           it="18e23f14c00" ut="18e23f14c00" version="33" sharedUserId="1000" />
  <shared-user name="android.uid.system" userId="1000" />
</packages>
"""


def _check_packages(r):
    arts, _, meta = r
    assert meta["packages"] == 2
    wa = arts[0]["data"]
    assert wa["package"] == "com.whatsapp" and wa["installer"] == "com.android.vending"
    assert wa["first_install"] == "2024-03-09T16:00:00Z" and arts[0]["ts"] == T0 / 1000
    assert wa["permissions"] == ["android.permission.INTERNET"] and wa["system_app"] is False
    assert arts[1]["data"]["system_app"] is True and arts[1]["data"]["shared_user"] == "android.uid.system"
    assert arts[0]["type"] == "phone.app" and arts[0]["category"] == "Executable"


def test_packages_xml_text_and_abx():
    assert hex(T0) == "0x18e23f14c00"
    _check_packages(_file(PACKAGES_XML.encode(), "packages.xml", "/data/system/packages.xml"))
    abx = _abx.write(ET.fromstring(PACKAGES_XML))
    assert abx.startswith(b"ABX\x00") and _abx.root_tag(abx[:64]) == "packages"
    r = _file(abx, "packages.xml", "/data/system/packages.xml")
    _check_packages(r)
    assert r[2]["format"] == "ABX"


def test_packages_list():
    data = (b"com.whatsapp 10150 0 /data/user/0/com.whatsapp default:targetSdkVersion=33 3003 0 1 1\n"
            b"com.example.debug 10200 1 /data/user/0/com.example.debug default:targetSdkVersion=30 none 0 1 1\n")
    arts, _, meta = _file(data, "packages.list", "/data/system/packages.list")
    assert meta["packages"] == 2 and arts[1]["data"]["debuggable"] is True and arts[0]["data"]["uid"] == "10150"
    assert _file(data, "notes.txt") is None or _file(data, "notes.txt")[2].get("app") != "android_packages_list"


WIFI_XML = """<?xml version='1.0' encoding='utf-8' standalone='yes' ?>
<WifiConfigStoreData>
<int name="Version" value="3" />
<NetworkList>
<Network>
<WifiConfiguration>
<string name="ConfigKey">&quot;HomeNet_5G&quot;WPA_PSK</string>
<string name="SSID">&quot;HomeNet_5G&quot;</string>
<null name="BSSID" />
<string name="PreSharedKey">&quot;example-passphrase&quot;</string>
<boolean name="HiddenSSID" value="false" />
<string name="RandomizedMacAddress">02:00:00:aa:bb:cc</string>
<string name="CreatorName">android.uid.system:1000</string>
<string name="CreationTime">time=03-09 21:30:00.000</string>
</WifiConfiguration>
<NetworkStatus>
<string name="SelectionStatus">NETWORK_SELECTION_ENABLED</string>
<boolean name="HasEverConnected" value="true" />
</NetworkStatus>
<IpConfiguration><string name="IpAssignment">DHCP</string><string name="ProxySettings">NONE</string></IpConfiguration>
</Network>
<Network>
<WifiConfiguration>
<string name="ConfigKey">&quot;CafeFree&quot;NONE</string>
<string name="SSID">&quot;CafeFree&quot;</string>
<string name="BSSID">aa:bb:cc:dd:ee:01</string>
</WifiConfiguration>
</Network>
</NetworkList>
</WifiConfigStoreData>
"""


def test_wifi_config_store_text_abx_and_wpa():
    for blob in (WIFI_XML.encode(), _abx.write(ET.fromstring(WIFI_XML))):
        arts, _, meta = _file(blob, "WifiConfigStore.xml", "/data/misc/wifi/WifiConfigStore.xml")
        assert meta["networks"] == 2
        h = arts[0]["data"]
        assert h["ssid"] == "HomeNet_5G" and h["security"] == "WPA_PSK" and h["pre_shared_key"] == "example-passphrase"
        assert h["has_ever_connected"] == "true" and h["creation_time_text"].startswith("time=03-09")
        assert h["randomized_mac"] == "02:00:00:aa:bb:cc" and h["ip_assignment"] == "DHCP"
        assert arts[1]["data"]["bssid"] == "aa:bb:cc:dd:ee:01" and arts[1]["data"]["security"] == "NONE"
        assert arts[0]["type"] == "phone.wifi"
    wpa = b'ctrl_interface=wlan0\n\nnetwork={\n\tssid="OldNet"\n\tpsk="oldpass"\n\tkey_mgmt=WPA-PSK\n\tpriority=1\n}\n'
    arts, _, meta = _file(wpa, "wpa_supplicant.conf", "/data/misc/wifi/wpa_supplicant.conf")
    assert arts[0]["data"]["ssid"] == "OldNet" and arts[0]["data"]["pre_shared_key"] == "oldpass"


def test_usagestats_xml_proto_and_obfuscated():
    begin = T0
    xml = (b'<?xml version="1.0"?><usagestats version="1" endTime="86400000"><packages>'
           b'<package lastTimeActive="3600000" package="com.whatsapp" timeActive="120000" lastEvent="2"/></packages>'
           b'<event-log><event time="60000" package="com.whatsapp" class="com.whatsapp.Main" type="1"/>'
           b'<event time="120000" package="com.whatsapp" class="com.whatsapp.Main" type="2"/></event-log></usagestats>')
    arts, _, meta = _file(xml, str(begin), f"/data/system/usagestats/0/daily/{begin}")
    assert meta["events"] == 3
    ev = [a for a in arts if a["data"]["usage_kind"] == "event"]
    assert ev[0]["ts"] == (begin + 60000) / 1000 and ev[0]["data"]["event"] == "activity resumed"
    assert arts[0]["type"] == "app.usage" and arts[0]["data"]["interval"] == "daily"
    pool = PB.field(1, 2) + PB.field(2, "com.example.chat") + PB.field(2, "com.example.chat.MainActivity")
    pkg = PB.field(2, 1) + PB.field(3, 3600000) + PB.field(4, 90000) + PB.field(6, 4)
    evt = PB.field(2, 1) + PB.field(4, 2) + PB.field(5, 30000) + PB.field(7, 1)
    proto = PB.field(1, 86400000) + PB.field(2, pool) + PB.field(3, 1) + PB.field(20, pkg) + PB.field(22, evt)
    arts, _, meta = _file(proto, str(begin), f"/data/system/usagestats/0/daily/{begin}")
    assert meta["format"] == "usagestats protobuf"
    assert arts[0]["data"]["package"] == "com.example.chat" and arts[0]["data"]["launch_count"] == 4
    assert arts[1]["data"]["class"] == "com.example.chat.MainActivity" and arts[1]["ts"] == (begin + 30000) / 1000
    obf = PB.field(1, 86400000) + PB.field(2, 1) + PB.field(20, PB.field(1, 7) + PB.field(3, 1000)) + \
        PB.field(22, PB.field(1, 7) + PB.field(2, 3) + PB.field(3, 5000) + PB.field(5, 1))
    arts, _, meta = _file(obf, str(begin), f"/data/system_ce/0/usagestats/daily/{begin}")
    assert "obfuscated" in meta["format"] and "mappings" in meta["note"]
    assert arts[1]["data"]["package_token"] == 7 and arts[1]["data"]["event"] == "activity resumed"
    # without the usagestats path hint a bare protobuf is not claimed
    r = _file(proto, str(begin), "/sdcard/Download/whatever")
    assert r is None or r[2].get("app") != "android_usagestats"


def test_notification_history():
    pool = PB.field(1, 2) + PB.field(2, "com.whatsapp") + PB.field(2, "individual_chat_defaults")
    n1 = PB.field(2, 1) + PB.field(4, 2) + PB.field(7, 10150) + PB.field(8, 0) + PB.field(9, T0) + \
        PB.field(10, "Ravi Kumar") + PB.field(11, "Are you coming?")
    blob = PB.field(1, pool) + PB.field(2, 1) + PB.field(3, n1)
    arts, _, meta = _file(blob, str(T0), f"/data/system_ce/0/notification_history/history/{T0}")
    d = arts[0]["data"]
    assert d["package"] == "com.whatsapp" and d["channel_name"] == "individual_chat_defaults"
    assert d["notification_title"] == "Ravi Kumar" and d["text"] == "Are you coming?" and arts[0]["ts"] == T0 / 1000
    assert arts[0]["type"] == "app.notification"


def test_bt_config():
    conf = (b"[Info]\nFileSource = Empty\nTimeCreated = 2024-03-09 21:30:00\n\n[Adapter]\nAddress = 22:22:aa:bb:cc:dd\n"
            b"Name = Test Phone\n\n[00:11:22:33:44:55]\nName = Car Kit\nDevClass = 2360344\nDevType = 1\n"
            b"Timestamp = 1710000000\nLinkKey = 00112233445566778899aabbccddeeff\nLinkKeyType = 5\n\n"
            b"[66:77:88:99:aa:bb]\nName = Earbuds\nDevType = 2\nTimestamp = 1710000100\n")
    arts, _, meta = _file(conf, "bt_config.conf", "/data/misc/bluedroid/bt_config.conf")
    assert meta["devices"] == 2
    assert arts[0]["data"]["role"] == "own adapter" and arts[0]["data"]["mac"] == "22:22:aa:bb:cc:dd"
    car = arts[1]["data"]
    assert car["name"] == "Car Kit" and car["paired"] is True and arts[1]["ts"] == 1710000000
    assert car["device_type"] == "classic (BR/EDR)" and arts[2]["data"]["paired"] is False
    assert "00112233" not in str(arts)   # the link key itself is never copied


def test_system_files_through_analyse():
    data = PACKAGES_XML.encode()
    op = lambda: io.BytesIO(data)  # noqa: E731
    a = analyse(op, "packages.xml", len(data), sniff(data[:65536], "packages.xml", op), AnalyseOptions())
    assert sum(1 for x in a.artifacts if x["type"] == "phone.app") == 2
