"""End-to-end check of the remote-access module with the REAL engine and parsers (synthetic data only).

Two evidence folders shaped like extracted images are ingested with analyser.ingest:
  PC-01   ProgramData/AnyDesk/ad_svc.trace (+ connection_trace.txt: same session in two logs),
          Program Files/TeamViewer/TeamViewer15_Logfile.log (local time; file received),
          Users/ravi/Downloads/invoice.pdf + report.pdf (the received files), $Extend/$J (USN journal: invoice.pdf
          created 2 s after the transfer), secret.xlsx received but absent from the folder.
  Phone-A data/data/com.anydesk.anydeskandroid/files/ad.trace (incoming session),
          data/data/com.android.providers.telephony/databases/mmssms.db (OTP + UPI debit SMS after the session).
The evidence time zone (Asia/Kolkata, examiner) is set before processing so the finalise hook converts local times.
run(tmp) asserts the parser output reaches the correlation and returns the case path."""
from __future__ import annotations

import datetime as dt
import os
import sqlite3
import struct

from analyser.core.case import Case

UTC = dt.timezone.utc
T_SESSION = dt.datetime(2024, 3, 10, 4, 30, 0, tzinfo=UTC)          # 10:00 IST


def _ft(d: dt.datetime) -> int:
    return int((d.timestamp() + 11644473600) * 10_000_000)


def usn_record(name: str, when: dt.datetime, entry: int, seq: int = 1, usn: int = 1000, reason: int = 0x80000100) -> bytes:
    nb = name.encode("utf-16-le")
    rl = (60 + len(nb) + 7) & ~7
    fref = entry | (seq << 48)
    head = struct.pack("<IHH", rl, 2, 0) + struct.pack("<QQ", fref, 5 | (5 << 48))
    head += struct.pack("<qQIIIIHH", usn, _ft(when), reason, 0, 0, 0x20, len(nb), 60)
    return (head + nb).ljust(rl, b"\0")


def build_folders(root: str) -> tuple[str, str]:
    pc = os.path.join(root, "PC-01")
    ph = os.path.join(root, "Phone-A")

    def w(base, rel, data):
        p = os.path.join(base, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb" if isinstance(data, bytes) else "w", **({} if isinstance(data, bytes) else
                                                                   {"encoding": "utf-8", "newline": "\n"})) as f:
            f.write(data)

    w(pc, "ProgramData/AnyDesk/ad_svc.trace", "\n".join([
        "   info 2024-03-10 04:29:58.100  gsvc  1234  5678  app.service - * Version 8.0.8",
        "   info 2024-03-10 04:30:00.200  gsvc  1234  5678  app.backend_session - Incoming session request: Caller (123456789)",
        "   info 2024-03-10 04:30:05.300  gsvc  1234  5678  app.session - Logged in from 203.0.113.50:50001 on relay 0a1b",
        "   info 2024-03-10 04:30:06.000  gsvc  1234  5678  app.session - Authenticated with permanent token.",
        "   info 2024-03-10 04:35:00.000  gsvc  1234  5678  app.file_transfer - Receiving file 'C:\\Users\\ravi\\Downloads\\invoice.pdf'",
        "   info 2024-03-10 04:37:00.000  gsvc  1234  5678  app.file_transfer - Receiving file 'C:\\Users\\ravi\\Downloads\\secret.xlsx'",
        "   info 2024-03-10 05:00:00.000  gsvc  1234  5678  app.session - Session closed by remote",
        ""]))
    w(pc, "ProgramData/AnyDesk/connection_trace.txt",
      "Incoming    2024-03-10, 04:30    Token    123456789    555666777\n")
    w(pc, "Program Files/TeamViewer/TeamViewer15_Logfile.log", "\n".join([
        "2024/03/10 11:30:00.100  1111  2222 S0   Connecting to partner 987654321",
        "2024/03/10 11:31:00.000  1111  2222 S0   Write file C:\\Users\\ravi\\Downloads\\report.pdf",
        "2024/03/10 11:40:00.000  1111  2222 S0   Session to 987654321 ended",
        ""]))
    w(pc, "Users/ravi/Downloads/invoice.pdf", b"%PDF-1.4 synthetic invoice\n" + b"0" * 2000)
    w(pc, "Users/ravi/Downloads/report.pdf", b"%PDF-1.4 synthetic report\n" + b"1" * 900)
    usn = usn_record("invoice.pdf", T_SESSION + dt.timedelta(minutes=5, seconds=2), 5000, usn=1000)
    usn += usn_record("unrelated.txt", T_SESSION + dt.timedelta(hours=3), 5001, usn=2000)
    w(pc, "$Extend/$J", usn)
    # phone
    w(ph, "data/data/com.anydesk.anydeskandroid/files/ad.trace", "\n".join([
        "   info 2024-03-10 07:30:00.000  main  100  200  app.backend_session - Incoming session request: Support (444555666)",
        "   info 2024-03-10 07:30:04.000  main  100  200  app.session - Logged in from 198.51.100.7:40000 on relay 1",
        "   info 2024-03-10 07:40:00.000  main  100  200  app.session - Session closed",
        ""]))
    db = os.path.join(ph, "data", "data", "com.android.providers.telephony", "databases", "mmssms.db")
    os.makedirs(os.path.dirname(db), exist_ok=True)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE sms (_id INTEGER PRIMARY KEY, thread_id INTEGER, address TEXT, date INTEGER, "
                "date_sent INTEGER, read INTEGER, status INTEGER, type INTEGER, body TEXT, service_center TEXT)")
    t0 = int(dt.datetime(2024, 3, 10, 7, 30, tzinfo=UTC).timestamp() * 1000)
    con.executemany("INSERT INTO sms(thread_id, address, date, date_sent, read, status, type, body) VALUES (?,?,?,?,1,-1,1,?)", [
        (1, "VM-HDFCBK", t0 + 600_000, t0 + 600_000, "482913 is your OTP for a transaction of Rs 25,000.00. Do not share it."),
        (1, "VM-HDFCBK", t0 + 1_200_000, t0 + 1_200_000,
         "Rs 25,000.00 debited from A/c XX1234 to VPA scam@ybl on 10-03-24. UPI Ref 407212345678. Not you? Call 1800"),
    ])
    con.commit()
    con.close()
    return pc, ph


def run(tmp) -> str:
    from analyser.features import remote_access as R
    from analyser.ingest import add_evidence, run_job
    root = str(tmp)
    pc, ph = build_folders(os.path.join(root, "src"))
    case = Case.create(os.path.join(root, "ws"), "Remote-access e2e")
    jobs = []
    for label, src in (("PC-01", pc), ("Phone-A", ph)):
        ev, job = add_evidence(case, src, label, None, {"workers": 0}, "tester")
        case.db.execute("INSERT OR REPLACE INTO evidence_tz(evidence_id, tz_name, source, set_by, set_at) "
                        "VALUES (?,?,?,?,?)", (ev, "Asia/Kolkata", "examiner", "tester", 0))
        case.db.commit()
        jobs.append((ev, job))
    path = case.path
    case.close()
    for _, job in jobs:
        run_job(path, job)
    case = Case(path)
    try:
        con = case.db
        types = dict(con.execute("SELECT type, COUNT(*) FROM artifacts WHERE type LIKE 'remote.%' GROUP BY type"))
        assert types.get("remote.session", 0) >= 3 and types.get("remote.file_transfer", 0) >= 3, types
        assert con.execute("SELECT COUNT(*) FROM ra_runs").fetchone()[0] >= 1, "finalise hook ran"
        res = R.result(con)
        assert not res["live"]
        pc_ev, ph_ev = jobs[0][0], jobs[1][0]
        ad = [s for s in res["sessions"] if s["app"] == "AnyDesk" and s["evidence_id"] == pc_ev]
        assert len(ad) == 1 and len(ad[0]["sources"]) >= 2, [(s["app"], s["start_raw"], s["remote_id"]) for s in ad]
        assert ad[0]["remote_ip"] == "203.0.113.50" and ad[0]["direction"] == "incoming"
        assert ad[0]["start_utc"] == T_SESSION.timestamp() and "ASSUMED" in ad[0]["utc_basis"]
        tr = {t["file_name"]: t for t in res["transfers"] if t["evidence_id"] == pc_ev}
        inv = tr["invoice.pdf"]
        rules = {m["rule"] for m in res["matches"] if m["transfer_id"] == inv["id"]}
        assert {"full_path", "usn_create"} <= rules, rules
        assert inv["found"] == "found" and inv["session_id"] == ad[0]["id"]
        assert tr["secret.xlsx"]["found"] == "not_found"
        rep = tr["report.pdf"]                      # TeamViewer log: LOCAL time, converted with the evidence zone
        assert rep["ts_utc"] == dt.datetime(2024, 3, 10, 6, 1, tzinfo=UTC).timestamp(), rep["utc_basis"]
        assert "examiner" in rep["utc_basis"] and rep["found"] == "found"
        kinds = {x["kind"] for x in res["leads"] if x["evidence_id"] == ph_ev}
        assert {"otp_after_session", "debit_after_session"} <= kinds, kinds
        return path
    finally:
        case.close()
