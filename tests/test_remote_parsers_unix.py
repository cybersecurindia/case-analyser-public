"""Remote-access parsers - macOS / Linux (and cross-platform formats): RustDesk / HopToDesk logs and TOML config,
AnyDesk and TeamViewer on macOS / Linux, RealVNC, VNC config, Chrome Remote Desktop host log; PATH_PATTERNS and the
artifact allow-list.

All inputs are SYNTHETIC (written from the documented formats; no real logs, no personal data).
"""
from __future__ import annotations

import datetime as dt
import fnmatch
import io

from analyser.extract import analyse, sniff
from analyser.extract.model import AnalyseOptions


def ts(s: str) -> float:
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()


def run(name: str, b: bytes, path: str | None = None):
    ti = sniff(b[:65536], name, lambda: io.BytesIO(b))
    return analyse(lambda: io.BytesIO(b), name, len(b), ti, AnalyseOptions(logical_path=path))


def by_type(a, t):
    return [x for x in a.artifacts if x["type"] == t]


RUSTDESK = """[2024-03-05 15:30:00.123456 +05:30] INFO [src/server/connection.rs:1622] #12 Connection opened from 203.0.113.80:43210.
[2024-03-05 15:30:05.000000 +05:30] INFO [src/server/connection.rs:2802] Permanent password accepted via logon-screen fallback
[2024-03-05 15:31:00.000000 +05:30] INFO [src/ui_cm_interface.rs:1140] transfer job log: {"id":1,"connId":12,"path":"C:\\\\Users\\\\op\\\\Downloads\\\\loan_app.apk","dir":false}
[2024-03-05 15:45:00.000000 +05:30] INFO [src/server/connection.rs:5582] #12 Connection closed: Peer close
"""


def test_rustdesk_linux_log_offset_converted():
    a = run("RustDesk_rCURRENT.log", RUSTDESK.encode(), "/home/op/.local/share/logs/RustDesk/server/RustDesk_rCURRENT.log")
    s = by_type(a, "remote.session")[0]
    d = s["data"]
    assert d["app"] == "RustDesk" and d["platform"] == "linux" and d["remote_ip"] == "203.0.113.80"
    assert d["time_basis"] == "utc" and d["start_ts"] == "2024-03-05T10:00:00Z" and s["ts"] == ts("2024-03-05 10:00:00")
    assert d["end_ts"] == "2024-03-05T10:15:00Z" and d["duration_s"] == 900 and d["auth"] == "password"
    x = by_type(a, "remote.file_transfer")[0]["data"]
    assert x["file_name"] == "loan_app.apk" and x["path"] == "C:\\Users\\op\\Downloads\\loan_app.apk"
    assert x["direction"] == "unknown" and x["session_key"] == d["session_key"]


def test_rustdesk_macos_and_hoptodesk():
    a = run("RustDesk_rCURRENT.log", RUSTDESK.encode(), "/Users/op/Library/Logs/RustDesk/RustDesk_rCURRENT.log")
    assert by_type(a, "remote.session")[0]["data"]["platform"] == "macos"
    a = run("HopToDesk_rCURRENT.log", RUSTDESK.encode(), "/Users/op/AppData/Roaming/HopToDesk/log/HopToDesk_rCURRENT.log")
    assert by_type(a, "remote.session")[0]["data"]["app"] == "HopToDesk"


def test_rustdesk_toml_config_and_peer():
    cfg = "id = '123456789'\npassword = '00secret'\nsalt = 'abc'\nkey_pair = [[1, 2], [3]]\n"
    a = run("RustDesk.toml", cfg.encode(), "/Users/op/AppData/Roaming/RustDesk/config/RustDesk.toml")
    t = by_type(a, "remote.tool")[0]["data"]
    assert t["local_id"] == "123456789" and t["permanent_password_set"] is True and "00secret" not in str(t)
    cfg2 = "rendezvous_server = 'rs.example:21116'\n[options]\ncustom-rendezvous-server = 'hbbs.example'\n"
    a = run("RustDesk2.toml", cfg2.encode(), "/home/op/.config/rustdesk/RustDesk2.toml")
    assert by_type(a, "remote.tool")[0]["data"]["rendezvous_server"] == "hbbs.example"
    peer = "password = [1, 2, 3]\n[info]\nusername = 'victim'\nhostname = 'VICTIM-PC'\nplatform = 'Windows'\n"
    a = run("987654321.toml", peer.encode(), "/home/op/.config/rustdesk/peers/987654321.toml")
    s = by_type(a, "remote.session")[0]["data"]
    assert s["direction"] == "outgoing" and s["remote_id"] == "987654321" and s["remote_name"] == "VICTIM-PC"
    assert s["remembered_password"] is True and "start_ts" not in s


def test_anydesk_linux_and_teamviewer_macos():
    tr = ("   info 2024-03-05 10:00:00.548       back   4388   1848  12  app.backend_session - Incoming session "
          "request: Remote Tech (987654321)\n")
    a = run("anydesk.trace", tr.encode(), "/var/log/anydesk.trace")
    s = by_type(a, "remote.session")[0]["data"]
    assert s["platform"] == "linux" and s["remote_id"] == "987654321"
    a = run("ad.trace", tr.encode(), "/Users/op/Library/Application Support/AnyDesk/ad.trace")
    assert by_type(a, "remote.session")[0]["data"]["platform"] == "macos"
    tv = ("2024/03/05 10:00:01.123  1234  5678 S0   CPersistentParticipantManager::AddParticipant: [1234567890,-1], "
          "type=3, name=HELPDESK\n2024/03/05 10:01:00.000  1234  5678 S0   Write file /Users/op/Downloads/x.pdf\n")
    a = run("TeamViewer15_Logfile.log", tv.encode(), "/Users/op/Library/Logs/TeamViewer/TeamViewer15_Logfile.log")
    x = by_type(a, "remote.file_transfer")[0]["data"]
    assert x["platform"] == "macos" and x["dst_path"] == "/Users/op/Downloads/x.pdf" and x["file_name"] == "x.pdf"


def test_realvnc_server_log():
    log = ("<13> 2024-03-05T10:00:00.000Z host vncserver[1234]: Connections: connected: 192.0.2.5::50123 (TCP)\n"
           "<13> 2024-03-05T10:00:03.000Z host vncserver[1234]: Connections: authenticated: 192.0.2.5::50123, as "
           "admin (f permissions)\n"
           "<13> 2024-03-05T10:20:00.000Z host vncserver[1234]: Connections: disconnected: 192.0.2.5::50123 "
           "([ViewerClosed] The remote user closed the connection)\n")
    a = run("vncserver.log", log.encode(), "/var/log/vncserver-x11.log")
    d = by_type(a, "remote.session")[0]["data"]
    assert d["app"] == "RealVNC" and d["remote_ip"] == "192.0.2.5" and d["user"] == "admin"
    assert d["time_basis"] == "utc" and d["duration_s"] == 1200


def test_vnc_configs():
    a = run("UltraVNC.ini", b"[ultravnc]\npasswd=0102030405060708\n[admin]\nFileTransferEnabled=1\n",
            "/Program Files/uvnc bvba/UltraVNC/UltraVNC.ini")
    t = by_type(a, "remote.tool")[0]["data"]
    assert t["app"] == "UltraVNC" and t["password_set"] is True and t["file_transfer_setting"] == "1"
    assert "0102030405060708" not in str(t)
    a = run("office.vnc", b"[Connection]\nHost=192.0.2.9\n", "/Users/op/Documents/office.vnc")
    assert by_type(a, "remote.session")[0]["data"]["remote_name"] == "192.0.2.9"


def test_chrome_remote_desktop_linux_log():
    log = ("2024-03-05 10:00:00 Client connected: someone@example.com/chromoting_ftl_abc\n"
           "2024-03-05 10:00:01 Channel IP for client: someone@example.com/chromoting_ftl_abc ip='198.51.100.9:4000' "
           "host_ip='10.0.0.2:5000' channel='video' connection='direct'\n"
           "2024-03-05 10:30:00 Client disconnected: someone@example.com/chromoting_ftl_abc\n")
    a = run("chrome_remote_desktop_20240305.log", log.encode(), "/tmp/chrome_remote_desktop_20240305.log")
    d = by_type(a, "remote.session")[0]["data"]
    assert d["remote_id"].startswith("someone@example.com") and d["remote_ip"] == "198.51.100.9"
    assert d["duration_s"] == 1800


def test_path_patterns_and_allow_list():
    from analyser.extract.parsers import remote
    from analyser.ingest.system_paths import classify
    pats = remote.PATH_PATTERNS
    assert {p["platform"] for p in pats} == {"windows", "macos", "linux"}
    assert all(set(p) >= {"platform", "glob", "what"} for p in pats)
    apps = " ".join(p["glob"].lower() + " " + p["what"].lower() for p in pats)
    for app in ("anydesk", "teamviewer", "ultraviewer", "rustdesk", "splashtop", "screenconnect", "anyviewer",
                "ammyy", "aeroadmin", "supremo", "hoptodesk", "radmin", "realvnc", "tightvnc", "ultravnc",
                "chrome remote desktop", "zoho", "logmein", "quickassist", "airdroid", ".rdp"):
        assert app in apps, app

    def hit(path):
        return any(fnmatch.fnmatch(path.lower(), p["glob"].lower()) for p in pats)
    assert hit("/users/op/appdata/roaming/anydesk/ad.trace")
    assert hit("/home/op/.local/share/logs/rustdesk/x.log")
    assert remote.patterns("macos") and all(p["platform"] == "macos" for p in remote.patterns("macos"))
    for p in ("/Users/op/AppData/Roaming/AnyDesk/ad.trace", "/Users/op/AppData/Roaming/UltraViewer/ConnectionLog.log",
              "/Users/op/AppData/Roaming/RustDesk/log/RustDesk_rCURRENT.log",
              "/Program Files (x86)/Splashtop/Splashtop Remote/Server/log/SPLog.txt",
              "/ProgramData/Splashtop/Temp/log/FTCLog.txt", "/Windows/SysWOW64/rserver30/Radm_log.htm",
              "/ProgramData/RealVNC-Service/vncserver.log", "/home/op/.config/rustdesk/RustDesk2.toml",
              "/opt/teamviewer/logfiles/TeamViewer15_Logfile.log", "/Users/op/Library/Logs/TeamViewer/x.log",
              "/Windows/Prefetch/RDPCLIP.EXE-12345678.pf", "/Users/op/Documents/work.rdp"):
        assert classify(p) == "artifact", p
