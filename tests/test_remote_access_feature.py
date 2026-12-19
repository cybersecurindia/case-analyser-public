"""Remote access & file transfers (analyser/features/remote_access.py): time normalisation, grouping, session links,
correlation rules, not-found flags, fraud leads, persistence, API, Excel and report annex.
Synthetic data only (tests/remote_access_fixtures.py); the end-to-end ingest test with the real parsers is
test_end_to_end_ingest_with_parsers (tests/remote_access_e2e.py: real engine + parsers on synthetic logs)."""
from __future__ import annotations

import json
import os
import sys
import time

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import remote_access_fixtures as F  # noqa: E402
from analyser.api.app import create_app  # noqa: E402
from analyser.features import remote_access as R  # noqa: E402

T0 = F.T0


@pytest.fixture()
def env(tmp_path):
    ids = F.build_case(str(tmp_path))
    yield ids
    ids["case"].close()


def _by_name(res, name):
    return next(t for t in res["transfers"] if t["file_name"] == name)


def _rules(res, tid):
    return {(m["rule"], m["confidence"]) for m in res["matches"] if m["transfer_id"] == tid}


# ------------------------------------------------------------------------------------------ helpers
def test_normalisers():
    assert R.norm_path(r"C:\Users\x\Downloads\a.pdf") == "/users/x/downloads/a.pdf"
    assert R.norm_path("ev2:/data/media/0/Download/a.pdf") == R.norm_path("/storage/emulated/0/Download/a.pdf")
    assert R.norm_path("a.pdf") is None
    assert R.path_matches("ev1:/Partition 2/Users/x/Downloads/a.pdf", r"C:\Users\x\Downloads\a.pdf")
    assert not R.path_matches("/Users/y/Downloads/a.pdf", r"C:\Users\x\Downloads\a.pdf")
    assert R.app_key("Any Desk") == "anydesk" and R.app_label("mstsc") == "Remote Desktop (RDP)"
    assert R.norm_rid("123 456 789") == "123456789"
    ids = R.intel_identifiers({"app": "AnyDesk", "remote_id": "123 456 789", "remote_ip": "203.0.113.50"},
                              include_ip=True)
    assert ("remote_id", "123456789", "AnyDesk 123 456 789") in ids
    assert not any(t == "ip" for t, _, _ in ids)          # documentation range: not a global address
    assert any(t == "ip" for t, _, _ in R.intel_identifiers({"remote_ip": "8.8.8.8"}, include_ip=True))


def test_time_conversion(env):
    z = R.Zones(env["case"].db)
    # PC: no examiner zone -> Windows registry suggestion (India Standard Time -> Asia/Kolkata), stated as such
    r = z.to_utc(env["pc"], "2024-03-10T10:00:00", "local:unknown")
    assert r["utc"] == T0 and r["tz"] == "Asia/Kolkata" and "registry" in r["utc_basis"]
    assert "not yet confirmed" in r["utc_basis"] and r["raw"] == "2024-03-10T10:00:00"
    # phone: examiner zone wins
    r = z.to_utc(env["phone"], "2024-03-10T10:00:00", "local:unknown")
    assert r["utc"] == T0 and "set by the examiner" in r["utc_basis"]
    # zone stated in the basis / in the value / utc
    assert z.to_utc(env["pc"], "2024-03-10T05:30:00", "local:Europe/London")["utc"] == T0 + 3600
    assert z.to_utc(env["pc"], "2024-03-10T04:30:00Z", "local:unknown")["utc"] == T0
    assert z.to_utc(env["pc"], T0, "utc")["utc_basis"].startswith("UTC as recorded")
    # unknown evidence zone: no UTC derived, raw kept
    r = z.to_utc(999, "2024-03-10T10:00:00", "local:unknown")
    assert r["utc"] is None and "zone unknown" in r["utc_basis"] and r["raw"]


def test_sessions_grouped_and_linked(env):
    res = R.analyse(env["case"].db)
    ad = [s for s in res["sessions"] if s["app"] == "AnyDesk" and s["evidence_id"] == env["pc"]]
    assert len(ad) == 1, "the same session in ad_svc.trace and connection_trace.txt is grouped"
    s = ad[0]
    assert {x["artifact_id"] for x in s["sources"]} == {env["s_ad"], env["s_ad2"]}
    assert "remote ID" in s["merge_rule"] and s["start_utc"] == T0 and s["end_utc"] == T0 + 1800
    assert s["auth"] == "accepted_by_user" and s["remote_ip"] == "203.0.113.50"
    src = next(x for x in s["sources"] if x["artifact_id"] == env["s_ad"])
    assert src["line"] == 2 and "Incoming session request" in src["raw_line"]
    inv = _by_name(res, "invoice.pdf")
    assert inv["session_id"] == s["id"] and inv["session_rule"] == "session_key"
    assert len(inv["sources"]) == 2, "the invoice transfer recorded in two logs is grouped"
    rep = _by_name(res, "report.docx")
    tv = next(x for x in res["sessions"] if x["id"] == rep["session_id"])
    assert tv["app"] == "TeamViewer" and rep["direction"] == "from_this_device"
    # different devices are never grouped
    assert len([x for x in res["sessions"] if x["app"] == "TeamViewer"]) == 2


def test_correlation_rules(env):
    res = R.analyse(env["case"].db)
    inv = _by_name(res, "invoice.pdf")
    rules = _rules(res, inv["id"])
    assert {("full_path", "high"), ("usn_create", "high"), ("usn_mft_reference", "high"), ("mft_created", "medium"),
            ("same_sha256", "high")} <= rules
    assert inv["found"] == "found" and inv["best_confidence"] == "high"
    copy = [m for m in res["matches"] if m["transfer_id"] == inv["id"] and m["rule"] == "same_sha256"]
    assert copy[0]["item_id"] == env["invoice_copy"]
    tool = _by_name(res, "tool.exe")
    assert ("executed_after", "high") in _rules(res, tool["id"]) and ("usn_create", "high") in _rules(res, tool["id"])
    assert tool["found"] == "trace_only" and R.NOT_FOUND in tool["found_note"]
    sec = _by_name(res, "secret.xlsx")
    assert sec["found"] == "not_found" and sec["found_note"] == R.NOT_FOUND
    assert not _rules(res, sec["id"]), "USN record 1 h later is outside the +-60 s window"
    old = _by_name(res, "old.docx")
    assert old["found"] == "found_deleted" and "overwritten" in old["found_note"]
    m = next(m for m in res["matches"] if m["transfer_id"] == old["id"])
    assert m["deleted"] and m["overwrite"] == "overwritten"
    rep = _by_name(res, "report.docx")
    assert ("full_path", "high") in _rules(res, rep["id"])
    # RDP drive redirection: inferred transfer derived from the shortcut, local copy = medium, never self-matched
    notes = _by_name(res, "notes.txt")
    assert notes["inferred"] and notes["artifact_id"] is None and "tsclient" in notes["inference_rule"]
    assert _rules(res, notes["id"]) == {("tsclient_copy", "medium")}


def test_window_parameter(env):
    res = R.analyse(env["case"].db, {"window_s": 3600})
    sec = _by_name(res, "secret.xlsx")
    assert ("usn_create", "high") in _rules(res, sec["id"])
    with pytest.raises(ValueError):
        R.analyse(env["case"].db, {"window_s": 0})


def test_zone_unknown_skips_time_rules(env):
    env["case"].db.execute("DELETE FROM artifacts WHERE type = 'win.system'")
    res = R.analyse(env["case"].db)
    inv = _by_name(res, "invoice.pdf")
    assert inv["ts_utc"] is None and "zone unknown" in inv["utc_basis"]
    assert any("time-window rules" in n for n in inv["notes"])
    rules = {r for r, _ in _rules(res, inv["id"])}
    assert "full_path" in rules and "usn_create" not in rules and "mft_created" not in rules


def test_fraud_leads(env):
    res = R.analyse(env["case"].db)
    kinds = {}
    for x in res["leads"]:
        kinds.setdefault(x["kind"], []).append(x)
    assert kinds["debit_after_session"][0]["delta_s"] == 1200
    assert "25,000.00" in kinds["debit_after_session"][0]["title"]
    assert kinds["otp_after_session"][0]["artifact_id"] == env["otp"]
    assert "bank_sms_after_session" not in kinds, "the SMS already decoded as a transaction is not counted twice"
    assert kinds["app_installed_after_session"][0]["artifact_id"] == env["newapp"]
    assert kinds["installed_before_first_session"][0]["delta_s"] == 7200
    assert kinds["accessibility_permission"] and kinds["unattended_access"]
    assert {x["evidence_id"] for x in kinds["same_remote_id_across_devices"]} == {env["pc"], env["phone"]}
    # window parameter: 5 minutes -> no transaction lead
    res2 = R.analyse(env["case"].db, {"fraud_window_min": 5})
    assert not [x for x in res2["leads"] if x["kind"] == "debit_after_session"]
    # outgoing / PC sessions produce no transaction leads
    assert all(x["evidence_id"] == env["phone"] for x in kinds["debit_after_session"])


def test_rebuild_persist_idempotent_audited(env):
    case = env["case"]
    c1 = R.rebuild(case, "tester")
    case.db.commit()
    a = R.result(case.db)
    c2 = R.rebuild(case, "tester")
    case.db.commit()
    b = R.result(case.db)
    assert c1 == c2 and not a["live"] and not a["stale"]
    strip = lambda r: json.dumps({k: r[k] for k in ("sessions", "transfers", "matches", "leads")}, sort_keys=True,  # noqa: E731
                                 default=str)
    assert strip(a) == strip(b)
    assert case.db.execute("SELECT COUNT(*) FROM ra_runs").fetchone()[0] == 2
    assert case.db.execute("SELECT COUNT(*) FROM audit WHERE action='remote_access.correlated'").fetchone()[0] == 2
    # artifacts untouched (raw values kept)
    d = json.loads(case.db.execute("SELECT data FROM artifacts WHERE id=?", (env["s_ad"],)).fetchone()[0])
    assert d["start_ts"] == "2024-03-10T10:00:00" and d["time_basis"] == "local:unknown"
    # determinism of the live computation
    assert strip(R.analyse(case.db)) == strip(R.analyse(case.db))
    # stale after new records
    F._art(case, env["trace"], "remote.session", None, "x", {"app": "AnyDesk", "direction": "incoming",
                                                            "start_ts": "2024-03-11T10:00:00"})
    assert R.result(case.db)["stale"]
    # finalise hook re-runs with the stored parameters
    R.rebuild(case, "tester", {"fraud_window_min": 30})
    out = R.on_ingest_finalise(case, "system")
    assert out["sessions"] == 5
    assert json.loads(case.db.execute("SELECT params FROM ra_runs ORDER BY id DESC").fetchone()[0])[
        "fraud_window_min"] == 30


def test_insight(env):
    case = env["case"]
    got = []
    R.remote_access_insights(case.db, lambda *a: got.append(a))
    assert not got
    R.rebuild(case, "tester")
    R.remote_access_insights(case.db, lambda *a: got.append(a))
    assert got and got[0][3]["view"] == "remote-access" and "4 session" in got[0][1]


def test_api_export_report(env):
    case = env["case"]
    ws = os.path.dirname(case.path)
    cid = case.id
    with TestClient(create_app(ws)) as cl:
        base = f"/api/cases/{cid}/remote-access"
        s = cl.get(f"{base}/summary").json()
        assert s["live"] and s["sessions"]["total"] == 4 and s["files_not_found"] == 2
        r = cl.post(f"{base}/rebuild?wait=1", json={"fraud_window_min": 60})
        assert r.status_code == 200 and r.json()["result"]["transfers"] == 6
        assert cl.post(f"{base}/rebuild?wait=1", json={"window_s": -1}).status_code == 400
        s = cl.get(f"{base}/summary", params={"evidence_id": env["pc"]}).json()
        assert not s["live"] and s["apps"] == ["AnyDesk", "Remote Desktop (RDP)", "TeamViewer"]
        assert s["transfers"]["to_this_device"] == 4 and s["transfers"]["inferred"] == 1 and s["fraud_leads"] == 1
        ss = cl.get(f"{base}/sessions", params={"direction": "incoming"}).json()["sessions"]
        assert len(ss) == 2 and ss[0]["transfers"] == 4
        tr = cl.get(f"{base}/transfers", params={"found": "not_found,trace_only"}).json()["transfers"]
        assert {t["file_name"] for t in tr} == {"secret.xlsx", "tool.exe"}
        tr = cl.get(f"{base}/transfers", params={"inferred": "1"}).json()["transfers"]
        assert [t["file_name"] for t in tr] == ["notes.txt"]
        inv = cl.get(f"{base}/transfers", params={"q": "invoice"}).json()["transfers"][0]
        assert inv["matched"]["item_id"] == env["invoice"] and inv["matched"]["confidence"] == "high"
        d = cl.get(f"{base}/transfers/{inv['id']}").json()
        assert d["session"]["app"] == "AnyDesk" and any(m["record"] and m["record"]["type"] == "win.usn"
                                                       for m in d["matches"])
        assert cl.get(f"{base}/transfers/999").status_code == 404
        sd = cl.get(f"{base}/sessions/{ss[0]['id']}").json()
        assert len(sd["transfers"]) == 4
        raw = cl.get(f"{base}/raw", params={"item_id": env["trace"], "line": 5, "context": 1}).json()
        assert [x["n"] for x in raw["lines"]] == [4, 5, 6] and raw["lines"][1]["hit"]
        assert "invoice.pdf" in raw["lines"][1]["text"]
        lv = cl.get(f"{base}/leads").json()
        assert lv["total"] >= 7 and "not evidence" in lv["note"]
        assert cl.get(f"{base}/tools").json()["tools"][0]["flags"]
        st = cl.get(f"{base}/status").json()
        assert st["run"]["version"] == R.VERSION and st["artifacts"] > 0
        # Excel
        r = cl.post(f"/api/cases/{cid}/xlsx?wait=1", json={"kind": "remote_access", "params": {}})
        assert r.status_code == 200, r.text
    from openpyxl import load_workbook

    from analyser.features import xlsx_export as X
    path = os.path.join(str(ws), "ra.xlsx")
    X.write_xlsx(case, X.normalise({"kind": "remote_access", "params": {}}), path, "tester")
    wb = load_workbook(path)
    assert {"Sessions", "File transfers", "Matches", "Leads"} <= set(wb.sheetnames)
    rows = list(wb["File transfers"].iter_rows(values_only=True))
    assert len(rows) == 7 and any(r[4] == "secret.xlsx" and R.NOT_FOUND in (r[17] or "") for r in rows)
    # report annex
    from analyser.features.report_render.model import build_model, normalise_settings
    st_ = normalise_settings({"include": {"remote_access": True, "findings": False}})
    m = build_model(case, st_, 1, time.time(), "tester")
    sec = [x for x in m["sections"] if x["anchor"] == "sec-remote-access"]
    assert sec and sec[0]["title"] == "Remote access and file transfers"
    text = json.dumps(sec[0]["blocks"])
    assert "invoice.pdf" in text and "investigative" in text.lower() and "[inferred]" in text
    m2 = build_model(case, normalise_settings({"include": {"findings": False}}), 2, time.time(), "tester")
    assert not [x for x in m2["sections"] if x["anchor"] == "sec-remote-access"]


def test_intel_and_watchlist_kinds(env):
    from analyser.features import intel, watchlists
    ids = intel.case_identifiers(env["case"].db)
    assert ("remote_id", "123456789") in ids and ("remote_id", "987654321") in ids
    assert watchlists.normalise("remote_id", "123 456 789")[0] == "123456789"
    from analyser.features import intel_store
    assert "remote_id" in intel_store.TYPES


def test_empty_case(tmp_path):
    from analyser.core.case import Case
    case = Case.create(str(tmp_path), "Empty")
    res = R.analyse(case.db)
    assert res["sessions"] == [] and res["transfers"] == [] and res["leads"] == []
    assert R.on_ingest_finalise(case, "system") is None
    s = R.summary(R.result(case.db), {})
    assert s["apps_found"] == 0
    case.close()


# ------------------------------------------------------------------------------------------ end to end
def _parsers_present() -> bool:
    try:
        import analyser.extract.parsers.remote.engine  # noqa: F401
        return True
    except ImportError:
        return False


@pytest.mark.skipif(not _parsers_present(), reason="remote-access parsers (analyser/extract/parsers/remote) not present")
def test_end_to_end_ingest_with_parsers(tmp_path):
    """Image-like folder with AnyDesk + TeamViewer logs ingested by the real engine: parser output -> correlation."""
    import remote_access_e2e as E
    E.run(tmp_path)


def test_repo_time_basis_spellings(env):
    z = R.Zones(env["case"].db)
    a = z.to_utc(env["pc"], "2024-03-10T10:00:00", "local_unknown")
    b = z.to_utc(env["pc"], "2024-03-10T10:00:00", "local:unknown")
    assert a["utc"] == b["utc"] == T0
    # already converted by the timezones feature: the applied zone is used
    c = z.to_utc(999, "2024-03-10T05:30:00", "local_assumed", zone_hint="Europe/London")
    assert c["utc"] == T0 + 3600 and "Europe/London" in c["utc_basis"]
    assert R._raw_time({"time_basis": "local_unknown", "ts_local": "2024-03-10T10:00:00"}, "start_ts", 5) == \
        "2024-03-10T10:00:00"


def test_derive_mobile_indicators(env):
    case = env["case"]
    pk = F._item(case, env["phone"], "ev2:/data/system/packages2.xml", "packages2.xml", size=10)
    F._art(case, pk, "phone.app", T0 - 3600, "com.anydesk.anydeskandroid",
           {"package": "com.anydesk.anydeskandroid", "identifier": "com.anydesk.anydeskandroid", "platform": "android",
            "first_install": "2024-03-10T03:30:00Z", "time_basis": "utc"}, "mobile:android:packages:x", "Executable")
    n1 = R.derive_mobile(case, "tester")
    n2 = R.derive_mobile(case, "tester")
    assert n1 == n2 and n1 >= 1
    rows = case.db.execute("SELECT item_id, data FROM artifacts WHERE type='remote.tool' AND "
                           "json_extract(data, '$.derived_at_finalise') = 1").fetchall()
    assert len(rows) == n1 and rows[0][0] == pk
