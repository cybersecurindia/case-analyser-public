"""Windows artifact parsers (analyser/extract/parsers/windows) + the Windows feature API.

Real samples in tests/fixtures/windows (see SOURCES.md there: plaso test_data and python-evtx test data, both
Apache-2.0); SYSTEM / SOFTWARE / UsrClass hives are synthetic (tests/fixtures/windows/hivebuild.py) so their
values are known exactly.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import io
import lzma
import pathlib
import shutil
import struct
import uuid

import pytest

from analyser.extract import analyse, sniff
from analyser.extract.model import AnalyseOptions

FIX = pathlib.Path(__file__).parent / "fixtures" / "windows"
_spec = importlib.util.spec_from_file_location("hivebuild", FIX / "hivebuild.py")
hb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hb)

pyevtx = pytest.importorskip("pyevtx")
pyscca = pytest.importorskip("pyscca")


def data(name: str) -> bytes:
    p = FIX / name
    if p.exists():
        return p.read_bytes()
    return lzma.decompress((FIX / (name + ".xz")).read_bytes())


def run(name: str, b: bytes, opts=None):
    ti = sniff(b[:65536], name, lambda: io.BytesIO(b))
    return analyse(lambda: io.BytesIO(b), name, len(b), ti, opts or AnalyseOptions())


def ts(s: str) -> float:
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()


def by_type(a, t):
    return [x for x in a.artifacts if x["type"] == t]


# ===================================================================== synthetic hives
USB_SERIAL = "4C530001231109115142"
USB_CLASS = "Disk&Ven_SanDisk&Prod_Cruzer_Blade&Rev_1.00"
VOL_GUID = "{A1B2C3D4-0000-1111-2222-333344445555}"
PROPS = "{83da6326-97a6-4088-9453-a1923f573b29}"


def _prop(code: str, when: float):
    return hb.K(code, [hb.raw("", 0xFFFF0010, struct.pack("<Q", hb.ft(when)))])


def system_hive() -> bytes:
    K = hb.K
    dev = "_??_USBSTOR#%s#%s&0#{53f56307-b6bf-11d0-94f2-00a0c91efb8b}" % (USB_CLASS, USB_SERIAL)
    inst = K(USB_SERIAL + "&0", [hb.sz("FriendlyName", "SanDisk Cruzer Blade USB Device")],
             [K("Properties", subkeys=[K(PROPS, subkeys=[_prop("0064", ts("2024-03-01 09:15:00")),
                                                         _prop("0066", ts("2024-03-05 18:42:10")),
                                                         _prop("0067", ts("2024-03-05 19:05:00"))])])],
             lw=ts("2024-03-05 18:42:11"))
    tz = K("TimeZoneInformation", [hb.dword("Bias", -330), hb.dword("ActiveTimeBias", -330),
                                   hb.dword("StandardBias", 0), hb.dword("DaylightBias", 0),
                                   hb.sz("StandardName", "@tzres.dll,-1352"), hb.sz("TimeZoneKeyName", "India Standard Time"),
                                   hb.binary("StandardStart", b"\0" * 16), hb.binary("DaylightStart", b"\0" * 16)])
    cs = K("ControlSet001", subkeys=[
        K("Control", subkeys=[K("ComputerName", subkeys=[K("ComputerName", [hb.sz("ComputerName", "RAVI-LAPTOP")])]),
                              tz, K("Windows", [hb.binary("ShutdownTime", struct.pack("<Q", hb.ft(ts("2024-03-06 22:10:00"))))])]),
        K("Enum", subkeys=[K("USBSTOR", subkeys=[K(USB_CLASS, subkeys=[inst])]),
                           K("USB", subkeys=[K("VID_0781&PID_5567", subkeys=[K(USB_SERIAL, [hb.sz("Service", "USBSTOR")])])])]),
        K("Services", subkeys=[
            K("Tcpip", subkeys=[K("Parameters", subkeys=[K("Interfaces", subkeys=[
                K("{11111111-2222-3333-4444-555555555555}", [hb.sz("DhcpIPAddress", "192.168.1.23"),
                                                             hb.dword("EnableDHCP", 1),
                                                             hb.dword("LeaseObtainedTime", int(ts("2024-03-05 18:43:00")))])])])]),
            K("bam", subkeys=[K("State", subkeys=[K("UserSettings", subkeys=[K("S-1-5-21-1-2-3-1001", [
                hb.binary("\\Device\\HarddiskVolume3\\Tools\\tor.exe",
                          struct.pack("<Q", hb.ft(ts("2024-03-05 19:00:00"))) + b"\0" * 16)])])])])]),
    ])
    root = K("ROOT", subkeys=[
        K("Select", [hb.dword("Current", 1)]), cs,
        K("MountedDevices", [hb.binary("\\DosDevices\\E:", dev.encode("utf-16-le")),
                             hb.binary("\\??\\Volume" + VOL_GUID.lower(), dev.encode("utf-16-le")),
                             hb.binary("\\DosDevices\\C:", b"\x11\x22\x33\x44" + struct.pack("<Q", 1048576))]),
    ])
    return hb.build(root, "SYSTEM")


def software_hive() -> bytes:
    K = hb.K
    cv = K("CurrentVersion", [hb.sz("ProductName", "Windows 10 Pro"), hb.sz("CurrentBuildNumber", "22631"),
                              hb.sz("DisplayVersion", "23H2"), hb.dword("InstallDate", int(ts("2023-11-20 08:00:00"))),
                              hb.sz("RegisteredOwner", "Ravi Mehta"), hb.dword("UBR", 3155)],
           [K("NetworkList", subkeys=[
               K("Profiles", subkeys=[K("{AAAAAAAA-0000-0000-0000-000000000001}", [
                   hb.sz("ProfileName", "HarbourCafe_WiFi"), hb.dword("NameType", 0x47), hb.dword("Category", 0),
                   hb.binary("DateCreated", hb.systemtime(2024, 3, 1, 10, 0, 0)),
                   hb.binary("DateLastConnected", hb.systemtime(2024, 3, 5, 18, 30, 0))])]),
               K("Signatures", subkeys=[K("Unmanaged", subkeys=[K("0102", [
                   hb.sz("ProfileGuid", "{AAAAAAAA-0000-0000-0000-000000000001}"),
                   hb.binary("DefaultGatewayMac", bytes.fromhex("a0b1c2d3e4f5"))])])])])])
    root = K("ROOT", subkeys=[K("Microsoft", subkeys=[
        K("Windows NT", subkeys=[cv]),
        K("Windows", subkeys=[K("CurrentVersion", subkeys=[
            K("Uninstall", subkeys=[K("VeraCrypt", [hb.sz("DisplayName", "VeraCrypt"), hb.sz("DisplayVersion", "1.26.7"),
                                                    hb.sz("InstallDate", "20240302"), hb.sz("Publisher", "IDRIX")])]),
            K("Run", [hb.sz("Updater", "C:\\Users\\Public\\upd.exe /silent")])])])])])
    return hb.build(root, "emRoot\\System32\\Config\\SOFTWARE")


def _file_item(name: str, folder=True) -> bytes:
    short = name.upper()[:8].encode() + b"\0"
    if len(short) % 2:
        short += b"\0"
    body = bytes([0x31 if folder else 0x32, 0]) + struct.pack("<IHHH", 0, 0x5865, 0x9C00, 0x10) + short
    long_ = name.encode("utf-16-le") + b"\0\0"
    ext = struct.pack("<HHI", 0, 9, 0xBEEF0004) + struct.pack("<HHHH", 0x5861, 0x5000, 0x5865, 0x9C00) + \
        struct.pack("<H", 0x2E) + b"\0\0" + struct.pack("<Q", (3 << 48) | 4242) + b"\0" * 8 + b"\0\0" + b"\0" * 8 + long_
    ext = struct.pack("<H", len(ext) + 2) + ext[2:]
    ext_off = 2 + len(body)
    item = body + ext + struct.pack("<H", ext_off)
    return struct.pack("<H", len(item) + 2) + item


def usrclass_hive() -> bytes:
    K = hb.K
    mycomp = struct.pack("<H", 20) + b"\x1f\x50" + uuid.UUID("20D04FE0-3AEA-1069-A2D8-08002B30309D").bytes_le
    vol = b"\x2fE:\\" + b"\0" * 20
    vol = struct.pack("<H", len(vol) + 2) + vol
    mru = hb.binary("MRUListEx", struct.pack("<iI", 0, 0xFFFFFFFF))
    folder = K("0", [hb.binary("0", _file_item("Secret Plans")), mru], lw=ts("2024-03-05 18:50:00"))
    bag = K("BagMRU", [hb.binary("0", mycomp), mru], [K("0", [hb.binary("0", vol), mru], [folder],
                                                        lw=ts("2024-03-05 18:45:00"))])
    root = K("ROOT", subkeys=[K("Local Settings", subkeys=[K("Software", subkeys=[K("Microsoft", subkeys=[
        K("Windows", subkeys=[K("Shell", subkeys=[bag])])])])])])
    return hb.build(root, "\\??\\C:\\Users\\Ravi\\AppData\\Local\\Microsoft\\Windows\\UsrClass.dat")


# ===================================================================== registry
def test_system_hive_synthetic():
    a = run("SYSTEM", system_hive())
    assert a.meta["windows_artifact"] == "registry" and a.meta["hive_type"] == "SYSTEM"
    assert a.meta["computer_name"] == "RAVI-LAPTOP"
    tz = a.meta["timezone"]
    assert tz["key_name"] == "India Standard Time" and tz["bias_minutes"] == -330 and tz["utc_offset"] == "UTC+05:30"
    assert tz["iana_guess"] == "Asia/Kolkata"
    usb = by_type(a, "win.usb")
    assert len(usb) == 1
    d = usb[0]["data"]
    assert d["serial"] == USB_SERIAL and d["vendor"] == "SanDisk" and d["product"] == "Cruzer Blade"
    assert d["first_connected"] == "2024-03-01T09:15:00Z" and d["last_connected"] == "2024-03-05T18:42:10Z"
    assert d["last_removal"] == "2024-03-05T19:05:00Z"
    assert d["drive_letters"] == ["E:"] and d["volume_guids"] == [VOL_GUID] and d["vid"] == "0781"
    assert usb[0]["ts"] == ts("2024-03-01 09:15:00") and usb[0]["category"] == "Log"
    assert usb[0]["locator"].startswith("win:reg:SYSTEM:ControlSet001\\Enum\\USBSTOR\\")
    shut = [x for x in by_type(a, "win.system") if x["data"]["kind"] == "shutdown"]
    assert shut[0]["ts"] == ts("2024-03-06 22:10:00")
    nic = by_type(a, "win.network.interface")[0]["data"]
    assert nic["ip_address"] == "192.168.1.23" and nic["lease_obtained"] == "2024-03-05T18:43:00Z"
    bam = by_type(a, "win.bam")[0]
    assert bam["data"]["name"] == "tor.exe" and bam["ts"] == ts("2024-03-05 19:00:00")
    assert any(e["type"] == "ip" and e["value"] == "192.168.1.23" for e in a.entities)


def test_software_hive_synthetic():
    a = run("SOFTWARE", software_hive())
    assert a.meta["hive_type"] == "SOFTWARE"
    os_ = a.meta["os"]
    assert os_["product_name"] == "Windows 10 Pro" and os_["build"] == "22631.3155" and os_["registered_owner"] == "Ravi Mehta"
    assert "Windows 11" in os_["product_name_note"]
    inst = [x for x in by_type(a, "win.system") if x["data"]["kind"] == "install_date"][0]
    assert inst["ts"] == ts("2023-11-20 08:00:00")
    wifi = by_type(a, "win.network.profile")[0]
    d = wifi["data"]
    assert d["profile_name"] == "HarbourCafe_WiFi" and d["network_type"] == "Wireless"
    assert d["first_connected_local"] == "2024-03-01 10:00:00" and d["last_connected_local"] == "2024-03-05 18:30:00"
    assert d["gateway_mac"] == "a0:b1:c2:d3:e4:f5" and wifi["ts"] is None   # local time: converted at finalise
    prog = by_type(a, "win.program.installed")[0]
    assert prog["data"]["name"] == "VeraCrypt" and prog["ts"] == ts("2024-03-02 00:00:00")
    run_ = by_type(a, "win.autorun")[0]
    assert run_["data"]["command"] == "C:\\Users\\Public\\upd.exe /silent"


def test_usrclass_shellbags_synthetic():
    a = run("UsrClass.dat", usrclass_hive())
    assert a.meta["hive_type"] == "USRCLASS" and a.meta["hive_user"] == "Ravi"
    paths = {x["data"]["path"]: x for x in by_type(a, "win.shellbag")}
    assert "My Computer" in paths and "E:" in paths
    sb = paths["E:\\Secret Plans"]
    assert sb["data"]["mft_entry"] == 4242 and sb["data"]["mft_sequence"] == 3
    assert sb["data"]["user"] == "Ravi" and sb["data"]["modified_local"]


def test_sam_real():
    a = run("SAM", data("SAM"))
    users = {x["data"]["username"]: x["data"] for x in by_type(a, "win.user")}
    g = users["gold_administrator"]
    assert g["rid"] == 1001 and g["login_count"] == 4 and g["last_login"] == "2016-10-11T19:52:35Z"
    assert g["password_last_set"] == "2015-11-23T02:59:18Z"
    assert users["Guest"]["disabled"] is True


def test_ntuser_real():
    a = run("NTUSER.DAT", data("NTUSER.DAT"))
    assert a.meta["hive_type"] == "NTUSER" and a.meta["hive_user"] == "bperry"
    urls = [x["data"]["url"] for x in by_type(a, "win.typed_url")]
    assert "http://www.catnews.com/" in urls
    ua = {x["data"]["name"]: x for x in by_type(a, "win.userassist")}
    assert ua["SpotifySetup.exe"]["data"]["run_count"] == 1 and ua["SpotifySetup.exe"]["ts"]
    rd = [x["data"]["name"] for x in by_type(a, "win.mru") if x["data"]["kind"] == "RecentDocs"]
    assert "ash_0.png" in rd
    osm = [x["data"]["path"] for x in by_type(a, "win.mru") if x["data"]["kind"] == "OpenSaveMRU"]
    assert any(p.endswith("Pictures\\ash.png") for p in osm)
    assert by_type(a, "win.mountpoint")


def test_amcache_real():
    a = run("Amcache.hve", data("Amcache.hve"))
    am = {x["data"]["name"]: x["data"] for x in by_type(a, "win.amcache")}
    assert am["7z.exe"]["sha1"] == "6c7ea8bbd435163ae3945cbef30ef6b9872a4591"
    assert by_type(a, "win.program.installed")


def test_renamed_and_garbage_hive_never_crash():
    a = run("ravi_system_export.bin", system_hive())
    assert a.meta.get("hive_type") == "SYSTEM"
    bad = b"regf" + b"\0" * 5000
    a = run("broken.hve", bad)
    assert a.status is None or a.status in ("error", "corrupt") or a.text is not None


# ===================================================================== event logs
def test_security_evtx_curated():
    a = run("Security.evtx", data("Security.evtx"))
    m = a.meta
    assert m["windows_artifact"] == "evtx" and m["evtx_channel"] == "Security" and m["evtx_records"] == 2261
    ev = by_type(a, "win.event")
    titles = [x["title"] for x in ev]
    assert any(t.startswith("User account created: WIN-03DLIIOFRRA\\fsir") for t in titles)
    logon = [x for x in ev if x["data"]["event_id"] == 4624]
    assert logon and all(x["data"]["logon_type"] not in (0, 5) for x in logon)
    assert any(x["data"]["logon_type_name"].startswith("Interactive") for x in logon)
    tc = [x for x in ev if x["data"]["event_id"] == 4616][0]
    assert tc["data"]["new_time"] and "vmtoolsd.exe" in tc["data"]["process"]
    grp = [x for x in ev if x["data"]["event_id"] == 4732]
    assert any(x["data"]["group"] == "Builtin\\Administrators" for x in grp)
    assert m["evtx_suppressed_noise"] > 0 and m["evtx_event_ids"]["4624"] == 583
    assert "4907" in a.text or "[4907]" in a.text   # every record searchable
    assert ev[0]["locator"].startswith("win:evtx:Security:")


def test_system_evtx_start_stop_services():
    a = run("System.evtx", data("System.evtx"))
    cats = a.meta["evtx_curated"]
    assert cats["service_install"] == 25 and cats["start_stop"] >= 30
    svc = [x for x in by_type(a, "win.event") if x["data"]["event_id"] == 7045][0]
    assert svc["data"]["service"] and svc["data"]["image_path"]
    assert any(x["data"]["event_id"] == 6008 for x in by_type(a, "win.event"))


def test_evtx_all_events_option():
    o = AnalyseOptions()
    o.evtx_all_events = True
    a = run("System.evtx", data("System.evtx"), o)
    assert len(by_type(a, "win.evtx.record")) + len(by_type(a, "win.event")) == a.meta["evtx_records"]


# ===================================================================== prefetch / lnk / jump lists
def test_prefetch_win10_compressed_and_xp():
    a = run("NOTEPAD.EXE-D8414F97.pf", data("NOTEPAD.EXE-D8414F97.pf"))
    p = by_type(a, "win.prefetch")
    assert a.meta["prefetch"]["format_version"] == 30 and a.meta["prefetch"]["run_count"] == 2
    assert p[0]["data"]["executable"] == "NOTEPAD.EXE" and p[0]["data"]["run_time"] == "2019-06-05T19:55:04Z"
    assert len(p) == 2 and p[0]["data"]["volumes"][0]["serial"] == "2CA3-D1AE"
    a = run("CMD.EXE-087B4001.pf", data("CMD.EXE-087B4001.pf"))
    assert a.meta["prefetch"]["format_version"] == 17 and by_type(a, "win.prefetch")[0]["data"]["executable"] == "CMD.EXE"


def test_lnk():
    a = run("NeroInfoTool.lnk", data("NeroInfoTool.lnk"))
    d = by_type(a, "win.lnk")[0]["data"]
    assert d["target_path"] == "C:\\Program Files (x86)\\Nero\\Nero 9\\Nero InfoTool\\InfoTool.exe"
    assert d["volume_serial"] == "70EC-FA33" and d["volume_label"] == "OS" and d["drive_type"] == "fixed"
    assert d["arguments"].startswith("-ScParameter=30002")
    a = run("example.lnk", data("example.lnk"))
    d = by_type(a, "win.lnk")[0]["data"]
    assert d["machine_id"] == "win-tj9qcsjkags" and d["mac_address"] == "00:1d:09:fa:5a:1c"


def test_jumplists():
    a = run("1b4dd67f29cb1962.automaticDestinations-ms", data("1b4dd67f29cb1962.automaticDestinations-ms"))
    j = by_type(a, "win.jumplist")
    assert len(j) == 7 and a.meta["application"] == "Windows Explorer"
    d = j[0]["data"]
    assert d["hostname"] == "student-pc1" and d["mac_address"] == "08:00:27:ac:3d:7f" and d["access_count"] >= 1
    a = run("5afe4de1b92fc382.customDestinations-ms", data("5afe4de1b92fc382.customDestinations-ms"))
    assert len(by_type(a, "win.jumplist")) == 9


# ===================================================================== recycle / srum / usn
def test_recycle_bin():
    a = run("$II3DF3L.zip", data("$II3DF3L.zip"))
    r = by_type(a, "win.recycle")[0]
    assert r["data"]["original_path"] == "C:\\Users\\nfury\\Documents\\Alloy Research\\StarFury.zip"
    assert r["data"]["size"] == 724919 and r["data"]["deleted"] == "2012-03-12T20:49:58Z"
    a = run("$I103S5F.jpg", data("$I103S5F.jpg"))
    assert by_type(a, "win.recycle")[0]["data"]["format_version"] == 2
    a = run("INFO2", data("INFO2"))
    assert by_type(a, "win.recycle")[0]["data"]["original_name"] == "lalsetup250.exe"


def test_srum():
    a = run("SRUDB.dat", data("SRUDB.dat"))
    assert a.meta["windows_artifact"] == "srum"
    assert a.meta["srum_counts"] == {"app_usage": 16183, "network_usage": 1840}
    net = by_type(a, "win.srum.network")
    assert any(x["data"]["bytes_sent"] == 3244 and "Cortana" in x["data"]["app"] for x in net)
    assert all(x["data"].get("user_sid", "S-1-").startswith("S-1-") for x in net[:50])


def test_usnjrnl():
    a = run("$J", data("$J"))
    assert a.meta["usn_records"] == 19
    u = by_type(a, "win.usn")
    ren = [x for x in u if x["data"]["action"] == "renamed"][0]
    assert ren["data"]["file_name"] == "first.txt" and ren["data"]["old_name"] == "Nieuw - Tekstdocument.txt"
    # sparse leading zeros (as in a real $J) are skipped
    a = run("$UsnJrnl:$J", b"\0" * (5 << 20) + data("$J"))
    assert a.meta["usn_records"] == 19


def test_non_artifacts_untouched():
    a = run("notes.txt", b"hello SYSTEM regf world")
    assert "windows_artifact" not in a.meta
    a = run("random.dat", b"\x00\x01" * 1000)
    assert "windows_artifact" not in a.meta


def test_local_to_utc_with_dst():
    from analyser.extract.parsers.windows._common import local_to_utc, tz_from_registry
    est = tz_from_registry({"Bias": 300, "DaylightBias": 0xFFFFFFC4, "StandardBias": 0, "TimeZoneKeyName":
                            "Eastern Standard Time", "StandardStart": bytes.fromhex("00000b00000001000200000000000000"),
                            "DaylightStart": bytes.fromhex("00000300000002000200000000000000")})
    assert local_to_utc(dt.datetime(2024, 7, 1, 12, 0), est) == ts("2024-07-01 16:00:00")   # EDT
    assert local_to_utc(dt.datetime(2024, 1, 15, 12, 0), est) == ts("2024-01-15 17:00:00")  # EST
    ist = tz_from_registry({"Bias": (-330) & 0xFFFFFFFF})
    assert local_to_utc(dt.datetime(2024, 3, 5, 18, 30), ist) == ts("2024-03-05 13:00:00")


# ===================================================================== logical folder (lab export) -> ingest -> API
def ntuser_ravi_hive() -> bytes:
    K = hb.K
    exp = K("Explorer", subkeys=[
        K("MountPoints2", subkeys=[K(VOL_GUID.lower(), lw=ts("2024-03-05 18:42:30"))]),
        K("RecentDocs", [hb.binary("0", "Harbour_payments.xlsx".encode("utf-16-le") + b"\0\0"),
                         hb.binary("MRUListEx", struct.pack("<iI", 0, 0xFFFFFFFF))], lw=ts("2024-03-05 18:55:00")),
        K("UserAssist", subkeys=[K("{CEBFF5CD-ACE2-4F4F-9178-9926F41749EA}", subkeys=[K("Count", [
            hb.binary("{1NP14R77-02R7-4R5Q-O744-2RO1NR5198O7}\\gbe.rkr",   # ROT13 of {1AC14E77-..}\tor.exe
                      struct.pack("<IIII", 0, 7, 3, 60000) + b"\0" * 44 + struct.pack("<Q", hb.ft(ts("2024-03-05 19:00:05"))) + b"\0" * 4)])])]),
        K("WordWheelQuery", [hb.binary("0", "harbour invoice".encode("utf-16-le") + b"\0\0"),
                             hb.binary("MRUListEx", struct.pack("<iI", 0, 0xFFFFFFFF))], lw=ts("2024-03-05 18:56:00")),
    ])
    root = K("ROOT", subkeys=[K("Software", subkeys=[K("Microsoft", subkeys=[K("Windows", subkeys=[
        K("CurrentVersion", subkeys=[exp])])])]), K("Control Panel"), K("Environment")])
    return hb.build(root, "\\??\\C:\\Users\\Ravi\\ntuser.dat")


def build_windows_folder(dest: pathlib.Path) -> pathlib.Path:
    """A logical export like labs produce: <dest>/C/... with hives, logs, prefetch, LNK, jump lists, recycle bin."""
    c = dest / "C"
    files = {
        "Windows/System32/config/SYSTEM": system_hive(), "Windows/System32/config/SOFTWARE": software_hive(),
        "Windows/System32/config/SAM": data("SAM"), "Windows/AppCompat/Programs/Amcache.hve": data("Amcache.hve"),
        "Windows/System32/winevt/Logs/Security.evtx": data("Security.evtx"),
        "Windows/System32/winevt/Logs/System.evtx": data("System.evtx"),
        "Windows/Prefetch/NOTEPAD.EXE-D8414F97.pf": data("NOTEPAD.EXE-D8414F97.pf"),
        "Windows/Prefetch/CMD.EXE-087B4001.pf": data("CMD.EXE-087B4001.pf"),
        "Windows/System32/sru/SRUDB.dat": data("SRUDB.dat"),
        "Users/Ravi/NTUSER.DAT": ntuser_ravi_hive(),
        "Users/Ravi/AppData/Local/Microsoft/Windows/UsrClass.dat": usrclass_hive(),
        "Users/bperry/NTUSER.DAT": data("NTUSER.DAT"),
        "Users/Ravi/AppData/Roaming/Microsoft/Windows/Recent/NeroInfoTool.lnk": data("NeroInfoTool.lnk"),
        "Users/Ravi/AppData/Roaming/Microsoft/Windows/Recent/AutomaticDestinations/1b4dd67f29cb1962.automaticDestinations-ms":
            data("1b4dd67f29cb1962.automaticDestinations-ms"),
        "$Recycle.Bin/S-1-5-21-1-2-3-1001/$II3DF3L.zip": data("$II3DF3L.zip"),
        "$Extend/$UsnJrnl_$J": data("$J"),
    }
    for rel, b in files.items():
        p = c / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b)
    return c


@pytest.fixture(scope="module")
def win_case(tmp_path_factory):
    import subprocess
    import sys
    root = pathlib.Path(__file__).resolve().parents[1]
    src = build_windows_folder(tmp_path_factory.mktemp("winsrc"))
    ws = tmp_path_factory.mktemp("win_ws")

    def cli(*args):
        r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=root, capture_output=True, text=True,
                           timeout=900)
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
        return r.stdout
    cid = cli("create-case", "--workspace", str(ws), "--name", "Windows Test").strip().splitlines()[-1]
    cli("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src), "--custodian", "Ravi Mehta", "--no-ocr")
    return str(ws), cid


def test_api_windows(win_case):
    from fastapi.testclient import TestClient
    from analyser.api.app import create_app
    ws, cid = win_case
    with TestClient(create_app(ws)) as cl:
        s = cl.get(f"/api/cases/{cid}/windows/summary").json()
        ev = s["evidences"][0]
        p = ev["profile"]
        assert p["computer_name"]["value"] == "RAVI-LAPTOP"
        assert p["timezone"]["value"]["key_name"] == "India Standard Time"
        assert p["os"]["value"]["registered_owner"] == "Ravi Mehta"
        assert {"Administrator", "gold_administrator"} <= {u["username"] for u in p["users"]}
        assert ev["families"]["execution"] > 0 and ev["families"]["events"] > 0
        kinds = {x["kind"] for x in ev["sources"]}
        assert {"registry", "evtx", "prefetch", "lnk", "jumplist", "recycle_bin", "srum", "usnjrnl"} <= kinds

        tz = cl.get(f"/api/cases/{cid}/windows/timezones").json()["timezones"]
        assert tz[0]["timezone"]["utc_offset"] == "UTC+05:30"

        usb = cl.get(f"/api/cases/{cid}/windows/usb").json()["devices"]
        d = [x for x in usb if x["serial"] == USB_SERIAL][0]
        assert d["drive_letters"] == ["E:"] and d["first_connected"] == "2024-03-01T09:15:00Z"
        assert d["users"] and d["users"][0]["user"] == "Ravi"          # MountPoints2 volume GUID join

        ex = cl.get(f"/api/cases/{cid}/windows/execution").json()
        progs = {g["key"]: g for g in ex["programs"]}
        tor = progs["tor.exe"]
        assert {x["source"] for x in tor["sources"]} == {"BAM", "UserAssist"} and tor["run_count"] == 7
        assert progs["notepad.exe"]["run_count"] == 2
        assert ex["derived"] is True

        fa = cl.get(f"/api/cases/{cid}/windows/file-access", params={"q": "Secret Plans"}).json()
        assert any(r["source"] == "ShellBag" and r["path"] == "E:\\Secret Plans" for r in fa["rows"])
        fa = cl.get(f"/api/cases/{cid}/windows/file-access", params={"source": "LNK"}).json()
        assert fa["rows"][0]["path"].endswith("InfoTool.exe")

        evs = cl.get(f"/api/cases/{cid}/windows/events", params={"category": "account"}).json()
        assert evs["total"] > 0 and any(f["value"] == "logon" for f in evs["facets"]["category"])

        wifi = cl.get(f"/api/cases/{cid}/windows/artifacts", params={"type": "win.network.profile"}).json()["rows"][0]
        assert wifi["data"]["last_connected"] == "2024-03-05T13:00:00Z"            # 18:30 IST -> UTC (derived)
        assert wifi["ts"] == "2024-03-05T13:00:00Z" and "DERIVED" in wifi["data"]["time_conversion"]

        sec = [x for x in ev["sources"] if x["name"] == "Security.evtx"][0]
        r = cl.get(f"/api/cases/{cid}/windows/evtx/{sec['item_id']}", params={"event_id": 4624}).json()
        assert r["total"] == 583 and r["total_records"] == 2261
        assert any(f["value"] == 4907 for f in r["facets"]["event_id"])
        r = cl.get(f"/api/cases/{cid}/windows/evtx/{sec['item_id']}", params={"q": "fsir", "page_size": 5}).json()
        assert r["total"] > 0 and len(r["rows"]) == 5

        # timeline-visible: artifacts carry ts and appear in the generic artifacts API
        tl = cl.get(f"/api/cases/{cid}/windows/artifacts", params={"family": "deleted"}).json()
        assert {f["value"] for f in tl["facets"]["type"]} == {"win.recycle", "win.usn"}
