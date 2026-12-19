"""Remote-access parsers - Windows (analyser/extract/parsers/remote: AnyDesk, TeamViewer, RDP, UltraViewer,
Splashtop, ScreenConnect, Radmin, TightVNC, UltraVNC + derived evidence).

All inputs are SYNTHETIC, written here from the documented formats (docs/validation/remote-access-parsers.md says
which formats are verified against public samples and which are best effort). No real logs, no personal data.
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import io
import pathlib

from analyser.extract import analyse, sniff
from analyser.extract.model import AnalyseOptions

FIX = pathlib.Path(__file__).parent / "fixtures" / "windows"
_spec = importlib.util.spec_from_file_location("hivebuild", FIX / "hivebuild.py")
hb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hb)


def ts(s: str) -> float:
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc).timestamp()


def run(name: str, b: bytes, path: str | None = None):
    ti = sniff(b[:65536], name, lambda: io.BytesIO(b))
    return analyse(lambda: io.BytesIO(b), name, len(b), ti, AnalyseOptions(logical_path=path))


def by_type(a, t):
    return [x for x in a.artifacts if x["type"] == t]


# ===================================================================== AnyDesk
AD_V7 = """   info 2024-03-05 09:59:58.100       gsvc   4388   1848                    service - * Version 7.1.11 (release/7.1 4ab2c1)
   info 2024-03-05 09:59:58.200       gsvc   4388   1848                    service - Client-ID: 123456789 (FPR: 0a1b2c3d).
   info 2024-03-05 10:00:00.548       back   4388   1848  12  app.backend_session - Incoming session request: Remote Tech (987654321)
   info 2024-03-05 10:00:01.000       gsvc   4388   1848  12  anynet.any_socket - Logged in from 203.0.113.7:58541 on relay 4b6e8a2b.
   info 2024-03-05 10:00:01.500       back   4388   1848  12  app.backend_session - Authenticated with permanent password.
   info 2024-03-05 10:00:02.000       back   4388   1848  12  app.session - Remote OS: Windows
   info 2024-03-05 10:05:00.000       back   4388   1848  12  app.prepare_task - Preparing files in 'C:\\Users\\op\\Documents\\Bank'.
   info 2024-03-05 10:05:01.000       back   4388   1848  12  app.local_file_transfer - Preparation of 3 files completed (io_ok).
   info 2024-03-05 10:20:00.000       back   4388   1848  12  app.session - Session stopped (disconnected).
"""
# AnyDesk 8.x style (no 6th numeric column, download line with a quoted path)
AD_V8 = """ info 2025-01-10 06:00:00.000  front  2010  2020  app.frontend_session - Outgoing session request: SUPPORT-PC (555666777)
 info 2025-01-10 06:00:05.000  front  2010  2020  app.ft_dst - Download of file 'C:\\Users\\op\\Downloads\\apk_install.apk' finished.
 info 2025-01-10 06:30:00.000  front  2010  2020  app.session - Session closed.
"""


def test_anydesk_trace_sessions_and_folder_transfer():
    a = run("ad_svc.trace", AD_V7.encode(), "/ProgramData/AnyDesk/ad_svc.trace")
    assert by_type(a, "win.remote_access")       # legacy artifacts kept
    s = by_type(a, "remote.session")
    assert len(s) == 1
    d = s[0]["data"]
    assert d["direction"] == "incoming" and d["remote_id"] == "987654321" and d["remote_ip"] == "203.0.113.7"
    assert d["remote_name"] == "Remote Tech" and d["auth"] == "permanent password" and d["remote_os"] == "Windows"
    assert d["start_ts"] == "2024-03-05T10:00:00Z" and d["end_ts"] == "2024-03-05T10:20:00Z"
    assert d["duration_s"] == 1200 and d["time_basis"] == "utc" and d["time_basis_assumed"] is True
    assert s[0]["ts"] == ts("2024-03-05 10:00:00") and s[0]["locator"].startswith("remote:anydesk:ad_svc.trace:")
    x = by_type(a, "remote.file_transfer")[0]["data"]
    assert x["direction"] == "from_this_device" and x["folder"] == "C:\\Users\\op\\Documents\\Bank"
    assert x["files_count"] == "3" and x["status"] == "completed" and "file_name" not in x   # names are not logged
    assert x["session_key"] == d["session_key"] == "AnyDesk|987654321|2024-03-05T10:00:00Z"
    t = by_type(a, "remote.tool")[0]["data"]
    assert t["local_id"] == "123456789" and t["version"] == "7.1.11"


def test_anydesk_v8_outgoing_and_utf16():
    raw = "\ufeff" + AD_V8
    a = run("ad.trace", raw.encode("utf-16-le"), "/Users/op/AppData/Roaming/AnyDesk/ad.trace")
    s = by_type(a, "remote.session")[0]["data"]
    assert s["direction"] == "outgoing" and s["remote_id"] == "555666777" and s["platform"] == "windows"
    x = by_type(a, "remote.file_transfer")[0]["data"]
    assert x["file_name"] == "apk_install.apk" and x["direction"] == "to_this_device"
    assert x["dst_path"] == "C:\\Users\\op\\Downloads\\apk_install.apk" and x["session_key"] == s["session_key"]


def test_anydesk_connection_trace_and_conf():
    b = ("Incoming    2024-03-05, 10:00    User    987654321    123456789\n"
         "Incoming    2024-03-06, 11:15    Passwd    987654321    123456789\n"
         "Outgoing    2024-03-07, 12:00    Token    444555666    123456789\n").encode()
    a = run("connection_trace.txt", b, "/ProgramData/AnyDesk/connection_trace.txt")
    s = [x["data"] for x in by_type(a, "remote.session")]
    assert [x["auth"] for x in s] == ["accepted_by_user", "password", "token (saved login)"]
    assert s[2]["direction"] == "outgoing" and s[0]["local_id"] == "123456789" and s[0]["start_ts"] == "2024-03-05T10:00:00Z"
    conf = ("ad.anynet.id=123456789\nad.anynet.alias=shop-pc@ad\nad.anynet.pwd_hash=abcdef0123\n"
            "ad.anynet.pwd_salt=99\nad.security.file_manager=true\n").encode()
    a = run("service.conf", conf, "/ProgramData/AnyDesk/service.conf")
    t = by_type(a, "remote.tool")[0]["data"]
    assert t["local_id"] == "123456789" and t["alias"] == "shop-pc@ad" and t["unattended_password_set"] is True
    assert "abcdef0123" not in str(t) and t["settings"]["ad.security.file_manager"] == "true"


# ===================================================================== TeamViewer
TV_LOG = """Start:              2024/03/05 09:59:00.000 (UTC+5:30:00)
Version:            15.51.5 (64-bit)
ID:                 1112223334
2024/03/05 10:00:01.123  1234  5678 S0   CPersistentParticipantManager::AddParticipant: [1234567890,-1], type=3, name=SUPPORT-PC
2024/03/05 10:00:02.000  1234  5678 S0   punch received a=198.51.100.20:5938: (*)
2024/03/05 10:01:00.000  1234  5678 S0   Write file C:\\Users\\op\\Downloads\\QuickSupport.exe
2024/03/05 10:02:00.000  1234  5678 S0   Send file C:\\Users\\op\\Documents\\statement.pdf
2024/03/05 10:03:00.000  1234  5678 S0   Download from "C:\\Temp\\tool.exe" to "C:\\Users\\op\\Desktop\\tool.exe"
2024/03/05 10:30:00.000  1234  5678 S0   Session to 1234567890 ended
"""


def test_teamviewer_log_sessions_transfers_local_time():
    a = run("TeamViewer15_Logfile.log", TV_LOG.encode(), "/Program Files/TeamViewer/TeamViewer15_Logfile.log")
    s = by_type(a, "remote.session")[0]
    d = s["data"]
    assert d["remote_id"] == "1234567890" and d["remote_name"] == "SUPPORT-PC" and d["remote_ip"] == "198.51.100.20"
    assert d["time_basis"] == "local:UTC+05:30" and s["ts"] is None   # local time: conversion left to correlation
    assert d["start_ts"] == "2024-03-05T10:00:01" and d["end_ts"] == "2024-03-05T10:30:00" and d["duration_s"] == 1799
    x = [y["data"] for y in by_type(a, "remote.file_transfer")]
    assert [(y["file_name"], y["direction"]) for y in x] == [
        ("QuickSupport.exe", "to_this_device"), ("statement.pdf", "from_this_device"), ("tool.exe", "to_this_device")]
    assert x[2]["src_path"] == "C:\\Temp\\tool.exe" and x[2]["dst_path"] == "C:\\Users\\op\\Desktop\\tool.exe"
    assert all(y["session_key"] == d["session_key"] for y in x)
    t = by_type(a, "remote.tool")[0]["data"]
    assert t["version"] == "15.51.5" and t["local_id"] == "1112223334"
    old = run("TeamViewer15_Logfile_OLD.log", TV_LOG.replace("(UTC+5:30:00)", "").encode(),
              "/Users/op/AppData/Roaming/TeamViewer/TeamViewer15_Logfile_OLD.log")
    assert by_type(old, "remote.session")[0]["data"]["time_basis"] == "local:unknown"


def test_teamviewer_connections():
    b = ("1234567890\tSUPPORT-PC\t05-03-2024 10:00:00\t05-03-2024 10:30:00\top\tRemoteControl\t"
         "{11111111-1111-1111-1111-111111111111}\n"
         "1234567890\tSUPPORT-PC\t06-03-2024 09:00:00\t06-03-2024 09:05:00\top\tFileTransfer\t"
         "{22222222-2222-2222-2222-222222222222}\n").encode()
    a = run("Connections_incoming.txt", b, "/Program Files (x86)/TeamViewer/Connections_incoming.txt")
    s = [x["data"] for x in by_type(a, "remote.session")]
    assert s[0]["direction"] == "incoming" and s[0]["session_type"] == "control" and s[0]["duration_s"] == 1800
    assert s[1]["session_type"] == "file_transfer" and s[1]["user"] == "op"
    assert by_type(a, "win.remote_access")


def test_teamviewer_registry_and_rdp_mru():
    K = hb.K
    sw = K("ROOT", subkeys=[K("Microsoft", subkeys=[K("Windows NT", subkeys=[K("CurrentVersion", [
        hb.sz("ProductName", "Windows 10 Pro")])])]),
        K("WOW6432Node", subkeys=[K("TeamViewer", [hb.dword("ClientID", 1112223334), hb.sz("Version", "15.51.5")],
                                    lw=ts("2024-03-01 08:00:00"))])])
    a = run("SOFTWARE", hb.build(sw, "SOFTWARE"))
    t = by_type(a, "remote.tool")[0]
    assert t["data"]["local_id"] == "1112223334" and t["data"]["version"] == "15.51.5"
    tsc = K("Terminal Server Client", subkeys=[K("Default", [hb.sz("MRU0", "10.20.30.40")]),
                                               K("Servers", subkeys=[K("10.20.30.40", [hb.sz("UsernameHint", "op")])])])
    root = K("ROOT", subkeys=[K("Software", subkeys=[K("Microsoft", subkeys=[tsc])]), K("Control Panel"),
                              K("Environment")])
    a = run("NTUSER.DAT", hb.build(root, "\\??\\C:\\Users\\op\\ntuser.dat"))
    s = [x for x in by_type(a, "remote.session")]
    assert {x["data"]["remote_name"] for x in s} == {"10.20.30.40"} and all(x["ts"] is None for x in s)
    assert all(x["data"]["direction"] == "outgoing" and "start_ts" not in x["data"] for x in s)


# ===================================================================== RDP .rdp file
def test_rdp_file_drive_redirection():
    rdp = ("screen mode id:i:2\r\nfull address:s:10.20.30.40\r\nusername:s:CORP\\operator\r\n"
           "drivestoredirect:s:*\r\nredirectclipboard:i:1\r\n")
    a = run("Default.rdp", b"\xff\xfe" + rdp.encode("utf-16-le"), "/Users/op/Documents/Default.rdp")
    t = by_type(a, "remote.tool")[0]["data"]
    assert t["remote_host"] == "10.20.30.40" and t["drive_redirection"] == "*" and t["clipboard_redirection"] is True
    assert by_type(a, "win.remote_access")[0]["data"]["host"] == "10.20.30.40"


# ===================================================================== derived evidence
def _ev(eid, prov, cat, t, **kw):
    return {"type": "win.event", "ts": ts(t), "title": "x", "locator": f"win:evtx:x:{eid}",
            "data": {"event_id": eid, "provider": prov, "category": cat, "record_id": kw.pop("rid", eid),
                     "channel": "c", **kw}}


def test_derived_rdp_sessions_from_events():
    from analyser.extract.parsers.remote import derived
    LSM = "Microsoft-Windows-TerminalServices-LocalSessionManager"
    arts = [
        _ev(1149, "Microsoft-Windows-TerminalServices-RemoteConnectionManager", "rdp", "2024-03-05 10:00:00",
            user="op", domain="HOST1", ip="203.0.113.9"),
        _ev(4624, "Microsoft-Windows-Security-Auditing", "logon", "2024-03-05 10:00:02", user="HOST1\\op",
            logon_type=10, ip="203.0.113.9"),
        _ev(21, LSM, "rdp", "2024-03-05 10:00:03", user="HOST1\\op", session_id="2", ip="203.0.113.9",
            address="203.0.113.9"),
        _ev(21, LSM, "rdp", "2024-03-05 08:00:00", user="HOST1\\admin", session_id="1", address="LOCAL"),
        _ev(24, LSM, "rdp", "2024-03-05 10:40:03", user="HOST1\\op", session_id="2", ip="203.0.113.9"),
        _ev(1024, "Microsoft-Windows-TerminalServices-ClientActiveXCore", "rdp_outgoing", "2024-03-06 09:00:00",
            server="files.example", ip=None),
        _ev(4624, "Microsoft-Windows-Security-Auditing", "logon", "2024-03-05 07:00:00", user="op", logon_type=2),
    ]
    r = {"artifacts": arts}
    derived.augment(r, "Security.evtx", "/Windows/System32/winevt/Logs/Security.evtx")
    s = [x["data"] for x in r["artifacts"] if x["type"] == "remote.session"]
    assert len(s) == 4 and all(x["inferred"] is True and x["inference_rule"] for x in s)
    lsm = [x for x in s if x.get("vendor_session_id") == "2"][0]
    assert lsm["start_ts"] == "2024-03-05T10:00:03Z" and lsm["end_ts"] == "2024-03-05T10:40:03Z"
    assert lsm["duration_s"] == 2400 and lsm["evidence_event_ids"] == [21, 24]
    out = [x for x in s if x["direction"] == "outgoing"][0]
    assert out["remote_name"] == "files.example"


def test_derived_screenconnect_and_chromoting():
    from analyser.extract.parsers.remote import derived
    from analyser.extract.parsers.windows import evtx as ev
    t, cat, ex = ev.h_screenconnect(0, {}, ["Tech Ravi connected"])
    assert cat == "screenconnect"
    t2, _, ex2 = ev.h_screenconnect(201, {}, ["Transferred files with action 'Transfer':\nsetup.exe\nnotes.txt\n\n"
                                              "Version: 23.9.8.8811"])
    c4 = ev.h_chromoting(4, {}, ["user@example.com/chromoting_ftl_1", "198.51.100.7:40000", "10.0.0.2:5000",
                                 "video", "direct"])
    assert c4[2]["ip"] == "198.51.100.7"
    arts = [_ev(0, "ScreenConnect Client (abc123)", "screenconnect", "2024-03-05 10:00:00", **ex),
            _ev(201, "ScreenConnect Client (abc123)", "screenconnect", "2024-03-05 10:05:00", **ex2),
            _ev(0, "ScreenConnect Client (abc123)", "screenconnect", "2024-03-05 10:30:00",
                message="Tech Ravi disconnected"),
            _ev(1, "chromoting", "chromoting", "2024-03-06 10:00:00", client="user@example.com/x"),
            _ev(4, "chromoting", "chromoting", "2024-03-06 10:00:01", **c4[2])]
    r = {"artifacts": arts}
    derived.augment(r, "Application.evtx", "")
    x = [a["data"] for a in r["artifacts"] if a["type"] == "remote.file_transfer"]
    assert [y["file_name"] for y in x] == ["setup.exe", "notes.txt"] and x[0]["action_recorded"] == "Transfer"
    s = [a["data"] for a in r["artifacts"] if a["type"] == "remote.session"]
    sc = [y for y in s if y["app"] == "ScreenConnect"][0]
    assert sc["remote_name"] == "Tech Ravi" and sc["duration_s"] == 1800 and x[0]["session_key"] == sc["session_key"]
    crd = [y for y in s if y["app"] == "Chrome Remote Desktop"]
    assert len(crd) == 2 and crd[1]["remote_ip"] == "198.51.100.7"


def test_derived_tsclient_and_execution():
    from analyser.extract.parsers.remote import derived
    arts = [
        {"type": "win.lnk", "ts": ts("2024-03-05 10:10:00"), "title": "Shortcut", "locator": "win:lnk:a.lnk",
         "data": {"target_path": "\\\\tsclient\\C\\Users\\client\\Desktop\\ledger.xlsx"}},
        {"type": "win.shellbag", "ts": None, "title": "folder", "locator": "win:reg:x",
         "data": {"path": "\\\\tsclient\\D\\Exports"}},                         # folder only -> no transfer
        {"type": "win.prefetch", "ts": ts("2024-03-05 10:01:00"), "title": "pf", "locator": "win:prefetch:p",
         "data": {"executable": "RDPCLIP.EXE", "run_count": 4}},
        {"type": "win.prefetch", "ts": ts("2024-03-05 09:00:00"), "title": "pf", "locator": "win:prefetch:q",
         "data": {"executable": "ANYDESK.EXE", "run_count": 2}},
        {"type": "win.program.installed", "ts": None, "title": "i", "locator": "win:reg:u",
         "data": {"name": "UltraViewer 6.6", "version": "6.6"}},
    ]
    r = {"artifacts": arts}
    derived.augment(r, "x", "")
    x = [a["data"] for a in r["artifacts"] if a["type"] == "remote.file_transfer"]
    assert len(x) == 1 and x[0]["file_name"] == "ledger.xlsx" and x[0]["inferred"] is True
    assert x[0]["method"] == "drive_redirection" and x[0]["client_drive"] == "C" and x[0]["direction"] == "unknown"
    tools = {(a["data"]["app"], a["data"]["kind"]) for a in r["artifacts"] if a["type"] == "remote.tool"}
    assert tools == {("Remote Desktop", "clipboard_redirection_process"), ("AnyDesk", "execution"),
                     ("UltraViewer", "installed")}


# ===================================================================== other Windows tools (best-effort formats)
def test_ultraviewer_generic_log():
    log = ("2024-03-05 10:00:00 Incoming connection from partner ID: 123 456 789 (203.0.113.50)\n"
           "2024-03-05 10:02:00 Receive file: C:\\Users\\op\\Downloads\\remit.apk\n"
           "2024-03-05 10:15:00 Session ended\n").encode("utf-16")
    a = run("UltraViewer_Log.txt", log, "/Users/op/AppData/Roaming/UltraViewer/UltraViewer_Log.txt")
    s = by_type(a, "remote.session")[0]["data"]
    assert s["app"] == "UltraViewer" and s["remote_id"] == "123456789" and s["remote_ip"] == "203.0.113.50"
    assert s["time_basis"] == "local:unknown" and s["parser_confidence"] == "low" and s["duration_s"] == 900
    x = by_type(a, "remote.file_transfer")[0]["data"]
    assert x["file_name"] == "remit.apk" and x["direction"] == "to_this_device"


def test_splashtop_upload_download():
    log = ("[15/03/2024 10:00:00] SessionStart from 198.51.100.4\n"
           "[15/03/2024 10:01:00] OnUploadRequest C:\\Users\\op\\Desktop\\anydesk.exe\n"
           "[15/03/2024 10:02:00] DownloadRequest C:\\Users\\op\\Documents\\aadhaar.pdf\n"
           "[15/03/2024 10:10:00] SessionStop\n").encode()
    a = run("SPLog.txt", log, "/Program Files (x86)/Splashtop/Splashtop Remote/Server/log/SPLog.txt")
    x = [y["data"] for y in by_type(a, "remote.file_transfer")]
    assert [(y["file_name"], y["direction"]) for y in x] == [("anydesk.exe", "to_this_device"),
                                                             ("aadhaar.pdf", "from_this_device")]
    s = by_type(a, "remote.session")[0]["data"]
    assert s["remote_ip"] == "198.51.100.4" and s["start_ts"] == "2024-03-15T10:00:00"
    from analyser.extract.parsers.remote._base import generic_time
    t, _ = generic_time("03/05/2024 10:00:00 x")
    assert t.iso == "2024-05-03T10:00:00" and "day-first assumed" in t.recorded   # flagged, never silent
    t, _ = generic_time("12/25/2024 10:00:00 x")
    assert t.iso == "2024-12-25T10:00:00" and "month-first" in t.recorded


def test_radmin_html_and_tightvnc():
    html = ("<html><body><table><tr><td>2024/03/05 10:00:00</td><td>Connection accepted from 192.0.2.10</td></tr>\n"
            "<tr><td>2024/03/05 10:20:00</td><td>Connection closed</td></tr></table></body></html>\n").encode()
    a = run("Radm_log.htm", html, "/Windows/SysWOW64/rserver30/Radm_log.htm")
    s = by_type(a, "remote.session")[0]["data"]
    assert s["app"] == "Radmin" and s["remote_ip"] == "192.0.2.10" and s["duration_s"] == 1200
    tv = ("[ 4424/ 5732] 2024-03-05 10:00:00.123 + Incoming connection from 192.0.2.77:50000\n"
          "[ 4424/ 5732] 2024-03-05 10:05:00.000 + Client 192.0.2.77 disconnected\n").encode()
    a = run("tvnserver.log", tv, "/ProgramData/TightVNC/Server/Logs/tvnserver.log")
    s = by_type(a, "remote.session")[0]["data"]
    assert s["app"] == "TightVNC" and s["remote_ip"] == "192.0.2.77" and s["end_ts"] == "2024-03-05T10:05:00"


def test_unrelated_logs_untouched():
    a = run("notes.log", b"2024-03-05 10:00:00 connection from 10.0.0.1 accepted, file C:\\x\\y.txt\n",
            "/Users/op/Documents/notes.log")
    assert not [x for x in a.artifacts if x["type"].startswith("remote.")]
    a = run("connections.txt", b"not a teamviewer file\n", "/Users/op/connections.txt")
    assert not a.artifacts and "teamviewer" in a.text
