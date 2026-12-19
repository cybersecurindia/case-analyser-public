"""Regression: AnyDesk trace with unquoted "Received <file> (<n> bytes)" lines (tests/remote_access_fixtures.AD_TRACE)
must give one remote.file_transfer per line, direction to_this_device ("in"), through parse -> ingest finalise ->
summary API. Also pins the direction contract of the TeamViewer / Splashtop rules (THIS device's perspective:
received = to_this_device = "in"). Synthetic data only."""
from __future__ import annotations

import io
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from remote_access_fixtures import AD_TRACE  # noqa: E402

from analyser.core.case import Case  # noqa: E402
from analyser.extract.analyse import AnalyseOptions, analyse  # noqa: E402
from analyser.extract.parsers.remote import anydesk, others, teamviewer  # noqa: E402
from analyser.extract.sniff import sniff  # noqa: E402

RECEIVED = [("invoice.pdf", 2048), ("tool.exe", 90112), ("secret.xlsx", None), ("old.docx", None)]


def _xfers(arts):
    return [a for a in arts if a["type"] == "remote.file_transfer"]


def test_parser_one_transfer_per_received_line():
    r = anydesk.parse_trace(AD_TRACE, "ad_svc.trace", "C:/ProgramData/AnyDesk/ad_svc.trace", 1000)
    x = [a["data"] for a in _xfers(r["artifacts"]) if a["data"].get("file_name")]
    assert [(d["file_name"], d.get("size") and int(d["size"])) for d in x] == RECEIVED
    assert {d["direction"] for d in x} == {"to_this_device"} and {d["status"] for d in x} == {"completed"}
    lines = AD_TRACE.splitlines()
    assert [d["line"] for d in x] == [5, 6, 7, 8] and all(d["raw_line"] == lines[d["line"] - 1].strip() for d in x)
    assert len({d["session_key"] for d in x}) == 1 and x[0]["session_key"].startswith("AnyDesk|123456789|")
    # prepare_task = the SENDING side (published research): folder-level, from this device
    f = [a["data"] for a in _xfers(r["artifacts"]) if a["data"].get("folder")]
    assert len(f) == 1 and f[0]["direction"] == "from_this_device"


def test_unquoted_patterns_are_conservative():
    def one(msg):
        line = f"   info 2024-03-10 10:09:00.000  gsvc  1234  5678  app.file_transfer - {msg}"
        return [(a["data"]["direction"], a["data"].get("file_name"))
                for a in _xfers(anydesk.parse_trace(line, "ad.trace", "C:/x/AnyDesk/ad.trace", 100)["artifacts"])]
    assert one("Received a request from 10.0.0.4") == []
    assert one("Received a request from x.exe") == []
    assert one("Download started.") == []
    assert one("Downloading file report.docx") == [("to_this_device", "report.docx")]
    assert one("Uploaded C:\\Users\\a\\My Docs\\x y.zip (size 12)") == [("from_this_device", "x y.zip")]
    assert one("Sending file 'C:\\Users\\a\\b.txt'") == [("from_this_device", "b.txt")]


def test_direction_contract_other_apps():
    def dirs(rules, msg):
        for r in rules:
            if r.rx.search(msg) and r.kind == "xfer":
                return r.xdir
    assert dirs(teamviewer.RULES, "Write file C:\\Users\\a\\in.pdf") == "to_this_device"
    assert dirs(teamviewer.RULES, "Send file C:\\Users\\a\\out.pdf") == "from_this_device"
    assert dirs(teamviewer.RULES, "Download from C:\\r\\a.pdf to C:\\l\\a.pdf") == "to_this_device"
    assert dirs(teamviewer.RULES, "Upload from C:\\l\\a.pdf to C:\\r\\a.pdf") == "from_this_device"
    assert dirs(others.SPLASHTOP_RULES, "OnUploadRequest C:\\a.exe") == "to_this_device"
    assert dirs(others.SPLASHTOP_RULES, "OnDownloadRequest C:\\a.exe") == "from_this_device"


def test_dispatch_and_summary_counts(tmp_path):
    from analyser.features import remote_access as R
    from analyser.ingest import add_evidence, run_job
    b = AD_TRACE.encode()
    a = analyse(lambda: io.BytesIO(b), "ad.trace", len(b), sniff(b, "ad.trace", lambda: io.BytesIO(b)),
                AnalyseOptions(logical_path="/Users/ravi/AppData/Roaming/AnyDesk/ad.trace"))
    assert len([x for x in _xfers(a.artifacts) if x["data"].get("file_name")]) == 4
    src = tmp_path / "src" / "Users" / "ravi" / "AppData" / "Roaming" / "AnyDesk"
    src.mkdir(parents=True)
    (src / "ad.trace").write_text(AD_TRACE + "\n", encoding="utf-8", newline="\n")
    case = Case.create(str(tmp_path / "ws"), "AnyDesk received files")
    ev, job = add_evidence(case, str(tmp_path / "src"), "PC", None, {"workers": 0}, "tester")
    path = case.path
    case.close()
    run_job(path, job)
    case = Case(path)
    try:
        n = case.db.execute("SELECT COUNT(*) FROM artifacts WHERE type='remote.file_transfer' AND "
                            "json_extract(data,'$.direction')='to_this_device'").fetchone()[0]
        assert n == 4, "ad.trace dispatched once, one artifact per received line"
        res = R.result(case.db)
        tin = sorted(t["file_name"] for t in res["transfers"] if t["direction"] == "to_this_device")
        assert tin == sorted(f for f, _ in RECEIVED)
        s = R.summary(res, {})["transfers"]
        assert s["to_this_device"] == 4 and s["from_this_device"] == 1, s
    finally:
        case.close()
