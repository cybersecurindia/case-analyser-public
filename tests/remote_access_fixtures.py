"""SYNTHETIC remote-access case (no real personal data) shared by tests/test_remote_access_feature.py and the UI seed
tests/ui/remote_access_seed.py. Records are inserted directly in the shape of the parser contract
(remote.session / remote.file_transfer / remote.tool), so the correlation can be tested without the parsers.

Evidence 1 "PC-01 disk image" (Windows; registry zone India Standard Time; logs in LOCAL time, zone unknown):
  AnyDesk incoming session from 123 456 789 / 203.0.113.50, in ad_svc.trace AND connection_trace.txt (grouped);
  transfers to the PC: invoice.pdf (file present: full path + size, USN create), tool.exe (no file; USN create +
  Prefetch execution -> trace only), secret.xlsx (nothing -> not found), old.docx (deleted entry, overwritten);
  TeamViewer outgoing session (UTC) to 987654321 with report.docx sent from the PC (session key);
  a shortcut to \\\\tsclient\\C\\Users\\bob\\notes.txt + a local notes.txt (RDP, inferred).
Evidence 2 "Phone-A extraction" (Android; examiner zone Asia/Kolkata; times UTC):
  AnyDesk incoming session; OTP SMS +10 min, UPI debit (bank SMS) +20 min, new app installed +30 min;
  AnyDesk installed 2 h before; accessibility service + unattended access enabled; TeamViewer to 987654321 too.
"""
from __future__ import annotations

import json
import time

from analyser.core.case import Case

T0 = 1_710_045_000.0          # 2024-03-10 04:30:00 UTC = 10:00:00 IST


def _ev(case, label):
    return case.db.execute("INSERT INTO evidence(label, source_root, added_at, status) VALUES (?,?,?, 'done')",
                           (label, f"/synthetic/{label}", T0 + 30 * 86400)).lastrowid


def _item(case, ev, vpath, name, size=None, sha=None, ctime=None, fs_path=None, deleted=0, mft=None, fn_created=None,
          text=None, category="Document"):
    iid = case.db.execute(
        "INSERT INTO items(evidence_id, vpath, name, ext, is_dir, size, category, ctime, mtime, sha256) "
        "VALUES (?,?,?,?,0,?,?,?,?,?)", (ev, vpath, name, name.rsplit(".", 1)[-1].lower() if "." in name else "",
                                          size, category, ctime, ctime, sha)).lastrowid
    if fs_path is not None:
        case.db.execute("INSERT INTO fs_meta(item_id, volume_id, fs_type, deleted, mft_entry, mft_sequence, fn_created, "
                        "fs_path) VALUES (?,?,?,?,?,?,?,?)", (iid, "p2", "ntfs", deleted, (mft or (None, None))[0],
                                                               (mft or (None, None))[1], fn_created, fs_path))
    if text is not None:
        case.db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)", (iid, name, text, ""))
    return iid


def _art(case, item, atype, ts, title, data, locator=None, cat="Log"):
    return case.db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data, locator) VALUES "
                           "(?,?,?,?,?,?,?)", (item, atype, cat, ts, title, json.dumps(data), locator)).lastrowid


AD_TRACE = "\n".join([
    "   info 2024-03-10 09:59:58.100  gsvc  1234  5678  app.service - Service started",
    "   info 2024-03-10 10:00:00.200  gsvc  1234  5678  app.backend_session - Incoming session request: Remote (123456789)",
    "   info 2024-03-10 10:00:05.300  gsvc  1234  5678  app.session - Logged in from 203.0.113.50:50001 on relay",
    "   info 2024-03-10 10:05:00.000  gsvc  1234  5678  app.prepare_task - Preparing files in 'C:\\Users\\ravi\\Downloads'",
    "   info 2024-03-10 10:05:00.500  gsvc  1234  5678  app.file_transfer - Received invoice.pdf (2048 bytes)",
    "   info 2024-03-10 10:06:00.000  gsvc  1234  5678  app.file_transfer - Received tool.exe (90112 bytes)",
    "   info 2024-03-10 10:07:00.000  gsvc  1234  5678  app.file_transfer - Received secret.xlsx",
    "   info 2024-03-10 10:08:00.000  gsvc  1234  5678  app.file_transfer - Received old.docx",
    "   info 2024-03-10 10:30:00.000  gsvc  1234  5678  app.session - Session closed by remote",
])


def build_case(root: str, name: str = "Remote-access synthetic") -> dict:
    case = Case.create(str(root), name)
    ids: dict = {"case": case}
    pc = ids["pc"] = _ev(case, "PC-01 disk image")
    ph = ids["phone"] = _ev(case, "Phone-A extraction")
    db = case.db
    # ------------------------------------------------------------------ PC: registry zone, logs, files
    hive = _item(case, pc, "ev1:/Windows/System32/config/SYSTEM", "SYSTEM", size=8192, category="Data File",
                 fs_path="/Windows/System32/config/SYSTEM")
    _art(case, hive, "win.system", None, "Time zone", {"kind": "timezone", "timezone": {
        "key_name": "India Standard Time", "standard_name": "India Standard Time", "utc_offset": "+05:30",
        "bias_minutes": -330}}, cat="Data File")
    trace = ids["trace"] = _item(case, pc, "ev1:/ProgramData/AnyDesk/ad_svc.trace", "ad_svc.trace", size=len(AD_TRACE),
                                 fs_path="/ProgramData/AnyDesk/ad_svc.trace", text=AD_TRACE, category="Log")
    conn = _item(case, pc, "ev1:/ProgramData/AnyDesk/connection_trace.txt", "connection_trace.txt", size=80,
                 fs_path="/ProgramData/AnyDesk/connection_trace.txt",
                 text="Incoming    2024-03-10, 10:00:30    User    123456789    123456789\n", category="Log")
    base = {"app": "AnyDesk", "platform": "windows", "source": "log", "time_basis": "local:unknown",
            "log_path": "C:\\ProgramData\\AnyDesk\\ad_svc.trace"}
    ids["s_ad"] = _art(case, trace, "remote.session", T0 + 19800, "AnyDesk incoming session from 123456789",
                       {**base, "direction": "incoming", "remote_id": "123456789", "remote_ip": "203.0.113.50",
                        "remote_port": 50001, "start_ts": "2024-03-10T10:00:00", "end_ts": "2024-03-10T10:30:00",
                        "local_id": "555 666 777",
                        "raw_line": AD_TRACE.splitlines()[1].strip()}, "remote:anydesk:ad_svc.trace:2")
    ids["s_ad2"] = _art(case, conn, "remote.session", T0 + 19830, "AnyDesk incoming 123456789",
                        {**base, "direction": "incoming", "remote_id": "123 456 789", "start_ts": "2024-03-10T10:00:30",
                         "auth": "accepted_by_user", "log_path": "C:\\ProgramData\\AnyDesk\\connection_trace.txt",
                         "raw_line": "Incoming    2024-03-10, 10:00:30    User    123456789    123456789"},
                        "remote:anydesk:connection_trace.txt:1")
    skey = "AnyDesk|123456789|2024-03-10T10:00:00"
    for n, (fname, size, minute, line) in enumerate([("invoice.pdf", 2048, "10:05:00", 5),
                                                     ("tool.exe", 90112, "10:06:00", 6),
                                                     ("secret.xlsx", None, "10:07:00", 7),
                                                     ("old.docx", None, "10:08:00", 8)]):
        d = {**base, "direction": "to_this_device", "file_name": fname,
             "dst_path": f"C:\\Users\\ravi\\Downloads\\{fname}", "ts": f"2024-03-10T{minute}", "status": "completed",
             "method": "file_manager", "session_key": skey, "inferred": False,
             "raw_line": AD_TRACE.splitlines()[line - 1].strip()}
        if size:
            d["size"] = size
        ids[f"t_{fname}"] = _art(case, trace, "remote.file_transfer", None, f"AnyDesk received {fname}", d,
                                 f"remote:anydesk:ad_svc.trace:{line}")
    # duplicate record of the invoice transfer in a second log (grouped)
    ids["t_dup"] = _art(case, conn, "remote.file_transfer", None, "AnyDesk received invoice.pdf",
                        {**base, "direction": "to_this_device", "file_name": "invoice.pdf", "size": 2048,
                         "ts": "2024-03-10T10:05:03", "log_path": "C:\\ProgramData\\AnyDesk\\connection_trace.txt",
                         "inferred": False}, "remote:anydesk:connection_trace.txt:9")
    t_inv = T0 + 300            # 10:05 IST
    ids["invoice"] = _item(case, pc, "ev1:/Partition 2/Users/ravi/Downloads/invoice.pdf", "invoice.pdf", size=2048,
                           sha="ab" * 32, ctime=t_inv + 2, fs_path="/Users/ravi/Downloads/invoice.pdf",
                           mft=(5000, 2), fn_created=t_inv + 2)
    ids["invoice_copy"] = _item(case, pc, "ev1:/Partition 2/Users/ravi/Desktop/inv (copy).pdf", "inv (copy).pdf",
                                size=2048, sha="ab" * 32, fs_path="/Users/ravi/Desktop/inv (copy).pdf")
    ids["old_deleted"] = _item(case, pc, "ev1:/Partition 2/Users/ravi/Downloads/old.docx", "old.docx", size=7000,
                               fs_path="/Users/ravi/Downloads/old.docx", deleted=1)
    db.execute("INSERT INTO recovery_status(item_id, status, overwritten_pct, checked_at) VALUES (?,?,?,?)",
               (ids["old_deleted"], "overwritten", 100.0, T0))
    usnj = _item(case, pc, "ev1:/Partition 2/$Extend/$UsnJrnl:$J", "$UsnJrnl:$J", size=4096, category="Log",
                 fs_path="/$Extend/$UsnJrnl:$J")
    ids["usn_inv"] = _art(case, usnj, "win.usn", t_inv + 2, "File created (USN journal): invoice.pdf",
                          {"file_name": "invoice.pdf", "action": "created", "mft_entry": 5000, "mft_sequence": 2,
                           "source": "usnjrnl"}, "win:usn:$J:1001")
    ids["usn_tool"] = _art(case, usnj, "win.usn", T0 + 361, "File created (USN journal): tool.exe",
                           {"file_name": "tool.exe", "action": "created", "mft_entry": 5001, "mft_sequence": 1,
                            "source": "usnjrnl"}, "win:usn:$J:1002")
    ids["usn_far"] = _art(case, usnj, "win.usn", T0 + 3600, "File created (USN journal): secret.xlsx",
                          {"file_name": "secret.xlsx", "action": "created", "source": "usnjrnl"}, "win:usn:$J:1003")
    pf = _item(case, pc, "ev1:/Partition 2/Windows/Prefetch/TOOL.EXE-1A2B3C4D.pf", "TOOL.EXE-1A2B3C4D.pf", size=4000,
               category="Executable", fs_path="/Windows/Prefetch/TOOL.EXE-1A2B3C4D.pf")
    ids["pf_tool"] = _art(case, pf, "win.prefetch", T0 + 420, "Program executed (Prefetch): TOOL.EXE",
                          {"executable": "TOOL.EXE", "run_count": 1, "source": "prefetch"}, "win:prefetch:x", "Executable")
    # TeamViewer outgoing (UTC) + file sent from the PC
    tvlog = _item(case, pc, "ev1:/Partition 2/Program Files/TeamViewer/Connections.txt", "Connections.txt", size=200,
                  fs_path="/Program Files/TeamViewer/Connections.txt", category="Log",
                  text="987654321\tHelpdesk\t10-03-2024 06:00:00\t10-03-2024 06:20:00\travi\tRemoteControl\t{x}\n")
    tvb = {"app": "TeamViewer", "platform": "windows", "source": "log", "time_basis": "utc",
           "log_path": "C:\\Program Files\\TeamViewer\\Connections.txt"}
    ids["s_tv"] = _art(case, tvlog, "remote.session", T0 + 5400, "TeamViewer outgoing 987654321",
                       {**tvb, "direction": "outgoing", "remote_id": "987654321", "remote_name": "Helpdesk",
                        "start_ts": "2024-03-10T06:00:00Z", "end_ts": "2024-03-10T06:20:00Z", "user": "ravi",
                        "session_type": "control", "session_key": "TV-1"}, "remote:teamviewer:Connections.txt:1")
    ids["report"] = _item(case, pc, "ev1:/Partition 2/Users/ravi/Documents/report.docx", "report.docx", size=5555,
                          fs_path="/Users/ravi/Documents/report.docx")
    ids["t_report"] = _art(case, tvlog, "remote.file_transfer", T0 + 5500, "TeamViewer sent report.docx",
                           {**tvb, "direction": "from_this_device", "file_name": "report.docx",
                            "src_path": "C:\\Users\\ravi\\Documents\\report.docx", "ts": "2024-03-10T06:01:40Z",
                            "session_key": "TV-1", "status": "completed", "inferred": False},
                           "remote:teamviewer:Connections.txt:2")
    # RDP: shortcut to a file on the client's drive + local copy
    lnkf = _item(case, pc, "ev1:/Partition 2/Users/ravi/AppData/Roaming/Microsoft/Windows/Recent/notes.txt.lnk",
                 "notes.txt.lnk", size=900, category="Data File",
                 fs_path="/Users/ravi/AppData/Roaming/Microsoft/Windows/Recent/notes.txt.lnk")
    ids["lnk_ts"] = _art(case, lnkf, "win.lnk", T0 + 7200, "Shortcut: \\\\tsclient\\C\\Users\\bob\\notes.txt",
                         {"local_path": "\\\\tsclient\\C\\Users\\bob\\notes.txt", "source": "lnk"}, "win:lnk:notes",
                         "Data File")
    ids["notes"] = _item(case, pc, "ev1:/Partition 2/Users/ravi/Desktop/notes.txt", "notes.txt", size=321,
                         fs_path="/Users/ravi/Desktop/notes.txt")
    # ------------------------------------------------------------------ phone
    db.execute("INSERT INTO evidence_tz(evidence_id, tz_name, source, set_by, set_at) VALUES (?,?,?,?,?)",
               (ph, "Asia/Kolkata", "examiner", "DC Demo", T0))
    adb = _item(case, ph, "ev2:/data/data/com.anydesk.anydeskandroid/files/ad.trace", "ad.trace", size=300,
                category="Log", text="info 2024-03-10 08:00:00.000 ... Incoming session request: Caller (444555666)\n")
    pb = {"app": "AnyDesk", "platform": "android", "source": "log", "time_basis": "utc",
          "log_path": "/data/data/com.anydesk.anydeskandroid/files/ad.trace"}
    ph0 = T0 + 3 * 3600         # 07:30 UTC
    ids["s_phone"] = _art(case, adb, "remote.session", ph0, "AnyDesk incoming 444555666",
                          {**pb, "direction": "incoming", "remote_id": "444555666", "remote_ip": "198.51.100.7",
                           "start_ts": ph0, "end_ts": ph0 + 600}, "remote:anydesk:ad.trace:1")
    ids["tool_phone"] = _art(case, adb, "remote.tool", ph0 - 7200, "AnyDesk (Android)",
                             {"app": "AnyDesk", "platform": "android", "package": "com.anydesk.anydeskandroid",
                              "install_ts": ph0 - 7200, "time_basis": "utc", "accessibility_service_enabled": True,
                              "unattended_access": True, "password_set": True, "source": "config"},
                             "remote:anydesk:system.xml:1", "Executable")
    tvp = _item(case, ph, "ev2:/data/data/com.teamviewer.quicksupport.market/files/log.txt", "log.txt", size=100,
                category="Log")
    ids["s_phone_tv"] = _art(case, tvp, "remote.session", ph0 + 86400, "TeamViewer outgoing 987654321",
                             {"app": "TeamViewer", "platform": "android", "direction": "outgoing",
                              "remote_id": "987 654 321", "start_ts": ph0 + 86400, "time_basis": "utc",
                              "source": "log"}, "remote:teamviewer:log.txt:3")
    sms = _item(case, ph, "ev2:/data/data/com.android.providers.telephony/databases/mmssms.db", "mmssms.db",
                size=40960, category="Database")
    ids["otp"] = _art(case, sms, "chat.message", ph0 + 600, "VM-HDFCBK: 482913 is your OTP",
                      {"app": "SMS (Android)", "direction": "in", "sender": "VM-HDFCBK",
                       "text": "482913 is your OTP for txn of Rs 25,000.00. Do not share it with anyone."},
                      "mobile:android:sms:mmssms:sms:11", "Chat")
    ids["debit_sms"] = _art(case, sms, "chat.message", ph0 + 1200, "VM-HDFCBK: debited",
                            {"app": "SMS (Android)", "direction": "in", "sender": "VM-HDFCBK",
                             "text": "Rs 25,000.00 debited from A/c XX1234 to VPA scam@ybl UPI Ref 407212345678."},
                            "mobile:android:sms:mmssms:sms:12", "Chat")
    ids["debit"] = _art(case, sms, "finance.transaction", ph0 + 1200, "Debit INR 25,000.00",
                        {"app": "SMS (Android)", "direction": "debit", "amount": 25000.0, "currency": "INR",
                         "vpa": "scam@ybl", "upi_ref": "407212345678",
                         "message_ref": "mobile:android:sms:mmssms:sms:12"}, "mobile:android:sms:12:txn", "Financial")
    pk = _item(case, ph, "ev2:/data/system/packages.xml", "packages.xml", size=5000, category="Data File")
    ids["newapp"] = _art(case, pk, "phone.app", ph0 + 1800, "com.example.quickloan · installed",
                         {"package": "com.example.quickloan", "first_install": "x", "time_basis": "utc"},
                         "mobile:android:packages:packages.xml:com.example.quickloan", "Executable")
    case.db.commit()
    return ids


def fresh(root, name="Remote-access synthetic") -> dict:
    ids = build_case(root, name)
    return ids


def now() -> float:
    return time.time()
