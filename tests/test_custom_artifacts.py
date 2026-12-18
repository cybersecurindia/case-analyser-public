"""Custom (examiner-defined) artifacts: analyser/extract/custom + analyser/features/custom_artifacts.py.

All fixtures are SYNTHETIC (fictional names, 555-style / reserved numbers, example VPAs).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.extract.custom import defs as D
from analyser.extract.custom import library as L
from analyser.extract.custom import timeconv
from analyser.extract.custom.engine import file_info, parse_file, to_artifacts
from analyser.extract.custom.examples import examples
from analyser.extract.custom.sqlsafe import SqlError, validate_select

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T = dt.datetime(2024, 3, 5, 10, 15, 2, tzinfo=dt.timezone.utc).timestamp()     # 1709633702
H = {"X-Examiner": "Examiner Q"}


def ex(def_id: str) -> dict:
    d = next(x for x in examples() if x["id"] == def_id)
    n, errs, _w = D.validate(d)
    assert not errs, errs
    return n


# ------------------------------------------------------------------ fixtures (files)
def make_calllog(p):
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE calls (_id INTEGER PRIMARY KEY, number TEXT, date INTEGER, duration INTEGER, type INTEGER, "
                "name TEXT, geocoded_location TEXT)")
    rows = [("+91 98765 43210", int(T * 1000), 65, 1, "Asha Fict", "India"),
            ("+91 98765 43211", int(T * 1000) + 60000, 0, 3, None, None),
            ("+919876543210", int(T * 1000) + 120000, 12, 2, "Asha Fict", "India")]
    con.executemany("INSERT INTO calls(number, date, duration, type, name, geocoded_location) VALUES (?,?,?,?,?,?)", rows)
    con.commit()
    con.close()


def make_signal(p):
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE conversations (id TEXT PRIMARY KEY, e164 TEXT, name TEXT, profileName TEXT, type TEXT)")
    con.execute("CREATE TABLE messages (id TEXT PRIMARY KEY, conversationId TEXT, type TEXT, body TEXT, sent_at INTEGER, "
                "received_at INTEGER, source TEXT)")
    con.execute("INSERT INTO conversations VALUES ('c1', '+15555550101', 'Bob Example', NULL, 'private')")
    con.executemany("INSERT INTO messages VALUES (?,?,?,?,?,?,?)", [
        ("m1", "c1", "incoming", "Meet at the dock, mail me bob@example.org", int(T * 1000), int(T * 1000) + 5, "+15555550101"),
        ("m2", "c1", "outgoing", "OK see you", int(T * 1000) + 60000, None, None),
        ("m3", "c1", "keychange", None, int(T * 1000) + 70000, None, None)])
    con.commit()
    con.close()


SMS_XML = ('<?xml version="1.0" encoding="UTF-8" standalone="yes" ?>\n<smses count="3">\n'
           f'<sms protocol="0" address="+15555550101" date="{int(T * 1000)}" type="1" body="Rs.500.00 debited from A/c '
           'XX1234 on 05-03-24 to VPA shop.fict@okaxis (UPI Ref No 412345678901)" read="1" contact_name="Bank" />\n'
           f'<sms protocol="0" address="+15555550102" date="{int(T * 1000) + 1000}" type="2" body="Reached home" read="1" '
           'contact_name="Mum" />\n'
           f'<sms protocol="0" address="+15555550102" date="bogus" type="1" body="bad date row" read="1" />\n</smses>\n')

UPI_TXT = ("Rs.500.00 debited from A/c XX1234 on 05-03-24 to VPA shop.fict@okaxis (UPI Ref No 412345678901). Not you?\n"
           "Rs 2,000.00 credited to your A/c XX5678 on 06Mar24 by VPA friend.fict@paytm (UPI Ref No 412312341234)\n"
           "Sent Rs.100.00 From HDFC Bank A/C x1234 To rahul.fict@okhdfcbank On 07/03/24 Ref 412345678903\n"
           "Your OTP is 123456. Do not share.\n")

APP_LOG = ("2024-03-05 10:15:02,123 ERROR [sync] upload failed for user asha@example.org\n"
           "garbage line\n"
           "2024-03-05T10:16:00Z [INFO] login ok\n")

CHAT_JSON = {"app": "FictChat", "conversations": [
    {"title": "Harbour crew", "messages": [
        {"from": "+15555550101", "to": "+15555550102", "ts": "2024-03-05T10:15:02+05:30", "text": "boat at 9"},
        {"from": "+15555550102", "to": "+15555550101", "ts": 1709633702000, "text": "ok"}]}]}

CSV_TXT = "Date;Amount;Payee;Ref\n05/03/2024 10:15;1,250.50;Fict Traders;R1\n06/03/2024 11:00;abc;Nobody;R2\n"

PLUGIN = '''
def match(info):
    return info["name"].endswith(".fict")

def parse(stream, info):
    for n, line in enumerate(stream.read().decode().splitlines(), 1):
        k, _, v = line.partition("=")
        yield {"key": k, "value": v, "_ts": 1709633702, "_locator": f"line={n}"}
'''


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    d = tmp_path_factory.mktemp("custom_src") / "Phone"
    d.mkdir()
    make_calllog(str(d / "calllog.db"))
    make_signal(str(d / "db.sqlite"))
    (d / "sms-20240305.xml").write_text(SMS_XML, encoding="utf-8")
    (d / "upi_sms.txt").write_text(UPI_TXT, encoding="utf-8")
    (d / "app.log").write_text(APP_LOG, encoding="utf-8")
    (d / "fictchat_export.json").write_text(json.dumps(CHAT_JSON), encoding="utf-8")
    (d / "bank.csv").write_text(CSV_TXT, encoding="utf-8")
    (d / "settings.fict").write_text("theme=dark\nuser=asha\n", encoding="utf-8")
    return d


def parse(defn, path, **kw):
    return parse_file(defn, str(path), file_info(str(path)), **kw)


def recs(res, out=0):
    return res["outputs"][out]["records"]


# ------------------------------------------------------------------ timestamps
@pytest.mark.parametrize("preset,raw", [
    ("unix_s", 1709633702), ("unix_s", "1709633702"), ("unix_ms", 1709633702000), ("unix_us", 1709633702000000),
    ("unix_ns", 1709633702000000000), ("webkit_us", (1709633702 + 11644473600) * 1_000_000),
    ("cocoa_s", 1709633702 - 978307200), ("cocoa_ns", (1709633702 - 978307200) * 1_000_000_000),
    ("dotnet_ticks", 1709633702 * 10_000_000 + 621355968000000000),
    ("filetime", (1709633702 + 11644473600) * 10_000_000),
    ("iso", "2024-03-05T10:15:02Z"), ("iso", "2024-03-05T15:45:02+05:30"), ("iso", "2024-03-05 10:15:02,000"),
    ("auto", 1709633702000), ("auto", (1709633702 + 11644473600) * 1_000_000), ("auto", "2024-03-05T10:15:02Z")])
def test_timestamp_presets(preset, raw):
    ts, basis = timeconv.convert(raw, preset)
    assert ts == pytest.approx(T, abs=1e-3), (preset, raw, basis)


def test_timestamp_timezone_and_range():
    ts, basis = timeconv.convert("2024-03-05 15:45:02", "iso", "+05:30")
    assert ts == pytest.approx(T) and "+05:30" in basis and "no offset" in basis
    ts, basis = timeconv.convert("05/03/2024 15:45", "format", "IST", "%d/%m/%Y %H:%M")
    assert ts == pytest.approx(T - 2)
    ts, basis = timeconv.convert(1709633702000, "unix_s")          # wrong preset -> out of range, not year 56000
    assert ts is None and "out of range" in basis
    with pytest.raises(ValueError):
        timeconv.parse_tz("Mars/Olympus")


# ------------------------------------------------------------------ SQL safety
@pytest.mark.parametrize("sql", [
    "DELETE FROM calls", "SELECT 1; DROP TABLE calls", "ATTACH DATABASE 'x.db' AS x", "PRAGMA writable_schema=1",
    "SELECT * FROM calls; SELECT 2", "WITH x AS (SELECT 1) DELETE FROM calls", "INSERT INTO calls VALUES (1)",
    "SELECT load_extension('evil')", "VACUUM", "UPDATE calls SET number='x'", "", "SELECT * FROM calls /* unterminated"])
def test_sql_rejected(sql):
    with pytest.raises(SqlError):
        validate_select(sql)


def test_sql_allowed_and_runtime_guards(files):
    for ok in ("SELECT * FROM calls;", "with x as (select 1 as a) select a from x",
               "SELECT 'DELETE; ATTACH' AS s, replace(number, ' ', '') FROM calls -- PRAGMA in comment",
               'SELECT "begin" FROM calls'):
        validate_select(ok)
    d = ex("example-android-calllog")
    d["outputs"][0]["sql"] = "SELECT readfile('/etc/passwd') AS x"   # not a built-in, but must never run
    res = parse(d, files / "calllog.db")
    assert res["outputs"][0]["total"] == 0 and res["outputs"][0]["errors"]
    d["outputs"][0]["sql"] = ("WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT count(*) AS n FROM c")
    d["outputs"][0]["timeout"] = 1
    t0 = time.monotonic()
    res = parse(d, files / "calllog.db")
    assert time.monotonic() - t0 < 10
    assert any("timed out" in e["message"] for e in res["outputs"][0]["errors"])
    before = open(files / "calllog.db", "rb").read()
    parse(ex("example-android-calllog"), files / "calllog.db")
    assert open(files / "calllog.db", "rb").read() == before                       # source never modified


# ------------------------------------------------------------------ each type
def test_sqlite_calllog_and_comms(files):
    d = ex("example-android-calllog")
    res = parse(d, files / "calllog.db")
    assert res["matched"] and "required tables/columns present" in res["reasons"]
    r = recs(res)
    assert [x["values"]["direction"] for x in r] == ["incoming", "missed", "outgoing"]
    assert r[0]["ts"] == pytest.approx(T) and r[0]["values"]["date"] == "2024-03-05T10:15:02Z"
    assert r[0]["values"]["duration_s"] == 65 and r[0]["locator"] == "row=1;rowid=1"
    assert r[0]["comm"]["sender"] == "+919876543210" and r[0]["comm"]["recipient"] == D.DEVICE_OWNER
    assert r[2]["comm"]["sender"] == D.DEVICE_OWNER
    assert ["phone", "+919876543210", "+91 98765 43210"] in [list(e) for e in r[0]["entities"]] or \
        any(e[0] == "phone" for e in r[0]["entities"])
    arts, comms, ents = to_artifacts({**d, "scope": "library"}, res)
    assert len(arts) == 3 and len(comms) == 3 and arts[0]["type"] == "custom.android.call"
    p = arts[0]["data"]["_custom"]
    assert p["definition_id"] == d["id"] and p["version"] == 1 and p["sha256"] == d["sha256"]
    assert arts[0]["locator"].startswith(f"custom:{d['id']}@v1:calls:row=1")
    assert arts[0]["data"]["_raw"]["date"] == int(T * 1000)
    # non-matching database
    res = parse(d, files / "db.sqlite", force=True)
    assert not res["matched"] and "missing table" in res["reasons"][-1]


def test_sqlite_signal_conversation(files):
    d = ex("example-signal-desktop")
    res = parse(d, files / "db.sqlite")
    msgs = recs(res, 0)
    assert len(msgs) == 2 and msgs[0]["comm"]["direction"] == "in" and msgs[1]["comm"]["direction"] == "out"
    assert msgs[1]["comm"]["recipient"] == "+15555550101"
    assert any(e[0] == "email" for e in msgs[0]["entities"])
    arts, comms, _e = to_artifacts(d, res)
    chat = [a for a in arts if a["type"] == "chat.message"]
    assert len(chat) == 2 and chat[0]["data"]["chat"] == "Bob Example" and chat[0]["data"]["custom_type"] == \
        "custom.signal.message" and chat[0]["data"]["text"].startswith("Meet")
    assert any(a["type"] == "custom.signal.conversation" for a in arts)


def test_xml_sms_backup_row_errors(files):
    d = ex("example-sms-backup-restore-xml")
    res = parse(d, files / "sms-20240305.xml")
    o = res["outputs"][0]
    assert res["matched"] and o["total"] == 3 and o["error_count"] == 1
    assert recs(res)[2]["errors"] and recs(res)[2]["values"]["date"] is None
    assert recs(res)[1]["comm"]["sender"] == D.DEVICE_OWNER and recs(res)[0]["values"]["read"] is True
    bad = parse(d, files / "app.log", force=True)
    assert not bad["matched"]


def test_regex_upi_and_app_log(files):
    d = ex("example-upi-sms")
    res = parse(d, files / "upi_sms.txt")
    deb, cre = recs(res, 0), recs(res, 1)
    assert [r["values"]["upi_ref"] for r in deb] == ["412345678901", "412345678903"]
    assert deb[0]["values"]["amount"] == 500.0 and deb[0]["values"]["vpa"] == "shop.fict@okaxis"
    assert deb[0]["locator"] == "line=1" and deb[1]["locator"] == "line=3"
    assert len(cre) == 1 and cre[0]["values"]["amount"] == 2000.0 and cre[0]["values"]["vpa"] == "friend.fict@paytm"
    assert any(e[0] == "upi" for e in deb[0]["entities"])
    log = parse(ex("example-generic-app-log"), files / "app.log")
    r = recs(log)
    assert len(r) == 2 and r[0]["values"]["level"] == "ERROR" and r[0]["values"]["component"] == "sync"
    assert r[0]["ts"] == pytest.approx(T + 0.123) and r[1]["ts"] == pytest.approx(T + 58)
    multi = D.validate({"id": "ml", "name": "ML", "kind": "regex", "match": {"name": ["*.txt"]},
                        "outputs": [{"name": "o", "artifact_type": "custom.ml", "mode": "multiline", "flags": "i",
                                     "pattern": r"credited.*?Ref No (?P<ref>\d{12})"}]})[0]
    r = recs(parse(multi, files / "upi_sms.txt"))
    assert r[0]["values"]["ref"] == "412312341234" and r[0]["locator"].startswith("line=2;")


def test_json_paths_parent_and_types(files):
    d, errs, _w = D.validate({
        "id": "fictchat", "name": "FictChat export", "kind": "json",
        "match": {"name": ["*_export.json"], "keys": ["conversations[*].messages"]},
        "outputs": [{"name": "messages", "artifact_type": "custom.fictchat.message", "category": "Chat",
                     "records": "conversations[*].messages[*]",
                     "fields": [{"name": "sender", "source": "from", "type": "text", "entity": "phone"},
                                {"name": "recipient", "source": "to", "type": "text"},
                                {"name": "sent", "source": "ts", "type": "timestamp", "preset": "auto"},
                                {"name": "text", "source": "text"},
                                {"name": "group", "source": "^.title"}],
                     "title": "{group}: {text}", "ts_field": "sent",
                     "comms": {"channel": "chat", "sender": "sender", "recipient": "recipient", "chat": "group",
                               "text": "text", "conversation": True}}]})
    assert not errs, errs
    res = parse(d, files / "fictchat_export.json")
    r = recs(res)
    assert len(r) == 2 and r[0]["values"]["group"] == "Harbour crew" and r[0]["title"] == "Harbour crew: boat at 9"
    assert r[0]["ts"] == pytest.approx(T - 5.5 * 3600) and r[1]["ts"] == pytest.approx(T)
    assert r[0]["comm"]["chat"] == "Harbour crew"
    d2 = {**d, "match": {**d["match"], "keys": ["nope"]}}
    assert not parse(d2, files / "fictchat_export.json")["matched"]


def test_csv_tsv(files):
    d, errs, _w = D.validate({
        "id": "bank-csv", "name": "Bank CSV", "kind": "csv", "match": {"name": ["bank.csv"], "headers": ["Amount", "Payee"]},
        "outputs": [{"name": "tx", "artifact_type": "custom.bank.tx",
                     "fields": [{"name": "when", "source": "Date", "type": "timestamp", "preset": "format",
                                 "format": "%d/%m/%Y %H:%M", "tz": "+05:30"},
                                {"name": "amount", "source": "amount", "type": "float"},
                                {"name": "payee", "source": "#3"}], "ts_field": "when", "title": "{payee} {amount}"}]})
    assert not errs, errs
    res = parse(d, files / "bank.csv")
    r = recs(res)
    assert len(r) == 2 and r[0]["values"]["amount"] == 1250.5 and r[0]["values"]["payee"] == "Fict Traders"
    assert r[0]["ts"] == pytest.approx(T - 2 - 5.5 * 3600)
    assert r[1]["errors"] and r[0]["locator"] == "row=2"


def test_python_plugin_engine(files):
    d, errs, _w = D.validate({"id": "fict-plugin", "name": "Fict settings", "kind": "python",
                              "match": {"name": ["*.fict"]}, "code": PLUGIN})
    assert not errs, errs
    res = parse(d, files / "settings.fict")
    r = recs(res)
    assert [x["values"]["key"] for x in r] == ["theme", "user"] and r[0]["ts"] == pytest.approx(T)
    assert d["enabled"] is False and d["code_sha256"]


def test_validation_messages():
    n, errs, _w = D.validate({"name": "x", "kind": "sqlite", "match": {}, "outputs": [
        {"name": "a", "artifact_type": "web.visit", "sql": "DELETE FROM t",
         "fields": [{"name": "1bad", "type": "nope"}], "ts_field": "missing"}]})
    paths = {e["path"] for e in errs}
    assert {"match", "outputs[0].artifact_type", "outputs[0].sql", "outputs[0].fields[0].name",
            "outputs[0].fields[0].type", "outputs[0].ts_field"} <= paths
    a, _, _ = D.validate(ex("example-android-calllog"))
    b = json.loads(json.dumps(a))
    b["enabled"], b["author"], b["version"] = True, "someone else", 7
    assert D.sha256_of(a) == D.sha256_of(b)                  # bookkeeping does not change the content hash
    b["outputs"][0]["title"] = "changed"
    assert D.sha256_of(a) != D.sha256_of(b)


# ------------------------------------------------------------------ library + case (API, real ingest)
@pytest.fixture(scope="module")
def env(files, tmp_path_factory):
    data = tmp_path_factory.mktemp("custom_data")
    ws = tmp_path_factory.mktemp("custom_ws")
    old = os.environ.get("ANALYSER_DATA_DIR")
    os.environ["ANALYSER_DATA_DIR"] = str(data)
    # enable the call-log example in the library BEFORE ingest: it must be applied at ingest time
    L.seed()
    L.set_enabled("example-android-calllog", True, "QA")

    def run(*args):
        r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True,
                           timeout=600, env={**os.environ})
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
        return r.stdout
    cid = run("create-case", "--workspace", str(ws), "--name", "Custom Test").strip().splitlines()[-1]
    run("ingest", "--workspace", str(ws), "--case", cid, "--path", str(files), "--custodian", "Asha Fict", "--no-ocr")
    with TestClient(create_app(str(ws))) as cl:
        yield {"cl": cl, "c": cid, "ws": ws, "data": data}
    if old is None:
        os.environ.pop("ANALYSER_DATA_DIR", None)
    else:
        os.environ["ANALYSER_DATA_DIR"] = old


def wait_job(cl, cid, jid, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        j = cl.get(f"/api/cases/{cid}/jobs/{jid}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.2)
    raise AssertionError("job did not finish")


def arts_of(cl, cid, typ):
    r = cl.get(f"/api/cases/{cid}/artifacts", params={"type": typ, "page_size": 500}).json()
    return r.get("items", r if isinstance(r, list) else [])


def test_library_seeded_and_ingest_applied(env):
    cl, cid = env["cl"], env["c"]
    lib = cl.get("/api/custom-artifacts/library").json()
    assert {d["id"] for d in lib} >= {e["id"] for e in examples()} and len(examples()) == 6
    files = sorted(os.listdir(os.path.join(env["data"], "custom_artifacts")))
    assert "example-upi-sms.json" in files and "audit.jsonl" in files
    calls = arts_of(cl, cid, "custom.android.call")
    assert len(calls) == 3, calls
    data = calls[0]["data"] if isinstance(calls[0]["data"], dict) else json.loads(calls[0]["data"])
    assert data["_custom"]["definition_id"] == "example-android-calllog" and data["_custom"]["sha256"]
    lst = cl.get(f"/api/cases/{cid}/custom-artifacts").json()
    s = next(d for d in lst["library"] if d["id"] == "example-android-calllog")
    assert s["artifacts"] == 3 and s["last_run"]["trigger"] == "ingest" and s["enabled"]
    # a second finalise (e.g. a new evidence) does not duplicate: items already scanned are skipped
    from analyser.core.case import Case
    from analyser.features.custom_artifacts import on_ingest_finalise
    path = os.path.join(env["ws"], f"{cid}.case") if os.path.isdir(os.path.join(env["ws"], f"{cid}.case")) else None
    if path is None:
        path = next(os.path.join(env["ws"], x) for x in os.listdir(env["ws"]) if x.startswith(cid))
    case = Case(path)
    try:
        on_ingest_finalise(case, "QA")
        case.db.commit()
    finally:
        case.close()
    assert len(arts_of(cl, cid, "custom.android.call")) == 3


def test_case_definition_save_test_run_rerun(env):
    cl, cid = env["cl"], env["c"]
    d = examples()[1]                        # SMS backup XML example, saved as a CASE definition
    d = {**d, "id": "sms-xml", "name": "SMS XML (case copy)"}
    d.pop("example", None)
    r = cl.post(f"/api/cases/{cid}/custom-artifacts", json={"definition": d, "scope": "case"}, headers=H)
    assert r.status_code == 200, r.text
    saved = r.json()["definition"]
    assert saved["version"] == 1 and saved["author"] == "Case Analyser (example)" and saved["sha256"]
    # candidates + live test on an item from the case
    cand = cl.post(f"/api/cases/{cid}/custom-artifacts/candidates", json={"definition": saved}).json()["items"]
    item = next(i for i in cand if i["name"].startswith("sms-"))
    t = cl.post(f"/api/cases/{cid}/custom-artifacts/test", json={"definition": saved, "item_id": item["item_id"]}).json()
    assert t["matched"] and t["outputs"][0]["total"] == 3 and t["outputs"][0]["records"][2]["errors"]
    assert t["sample_artifact"]["data"]["_custom"]["definition_id"] == "sms-xml"
    # upload sample: parsed, not stored
    n_items = len(cl.get(f"/api/cases/{cid}/items", params={"page_size": 1}).json().get("items", []))
    up = cl.post(f"/api/cases/{cid}/custom-artifacts/test-upload", data={"definition": json.dumps(saved)},
                 files={"file": ("other.xml", SMS_XML.encode(), "text/xml")}, headers=H).json()
    assert up["matched"] and up["sample"]["stored"] is False and up["outputs"][0]["total"] == 3
    assert len(cl.get(f"/api/cases/{cid}/items", params={"page_size": 1}).json().get("items", [])) == n_items
    # run job -> chat.message artifacts with provenance, comms, conversations
    j = cl.post(f"/api/cases/{cid}/custom-artifacts/run", json={"definition_ids": ["case:sms-xml"]}, headers=H).json()
    job = wait_job(cl, cid, j["job_id"])
    assert job["status"] == "done", job
    msgs = [a for a in arts_of(cl, cid, "chat.message") if "custom:sms-xml@" in (a.get("locator") or "")]
    assert len(msgs) == 3
    ids1 = sorted(a["id"] if "id" in a else a["artifact_id"] for a in msgs)
    convs = cl.get(f"/api/cases/{cid}/conversations").json()
    assert any(c.get("app") == "SMS XML (case copy)" for c in convs["items"])
    # re-run: idempotent (same ids, same count)
    j = cl.post(f"/api/cases/{cid}/custom-artifacts/run", json={"definition_ids": ["case:sms-xml"]}).json()
    assert wait_job(cl, cid, j["job_id"])["status"] == "done"
    msgs2 = [a for a in arts_of(cl, cid, "chat.message") if "custom:sms-xml@" in (a.get("locator") or "")]
    assert sorted(a["id"] if "id" in a else a["artifact_id"] for a in msgs2) == ids1
    # edit -> version 2, re-run replaces (locator now v2, still 3 rows, same ids)
    saved["outputs"][0]["title"] = "SMS {address}: {body}"
    r = cl.post(f"/api/cases/{cid}/custom-artifacts", json={"definition": saved, "scope": "case"}).json()
    assert r["definition"]["version"] == 2
    lst = cl.get(f"/api/cases/{cid}/custom-artifacts").json()
    assert next(d for d in lst["case"] if d["id"] == "sms-xml")["stale"] is True
    j = cl.post(f"/api/cases/{cid}/custom-artifacts/run", json={"definition_ids": ["case:sms-xml"]}).json()
    assert wait_job(cl, cid, j["job_id"])["status"] == "done"
    msgs3 = [a for a in arts_of(cl, cid, "chat.message") if "custom:sms-xml@" in (a.get("locator") or "")]
    assert len(msgs3) == 3 and all("@v2:" in a["locator"] for a in msgs3)       # updated in place: same ids
    assert sorted(a["id"] if "id" in a else a["artifact_id"] for a in msgs3) == ids1
    assert all(a["title"].startswith("SMS ") for a in msgs3)
    saved = r["definition"]
    saved["outputs"][0]["xpath"] = "./sms[@type='1']"                           # fewer records: the rest go
    r = cl.post(f"/api/cases/{cid}/custom-artifacts", json={"definition": saved, "scope": "case"}).json()
    j = cl.post(f"/api/cases/{cid}/custom-artifacts/run", json={"definition_ids": ["case:sms-xml"]}).json()
    assert wait_job(cl, cid, j["job_id"])["status"] == "done"
    msgs4 = [a for a in arts_of(cl, cid, "chat.message") if "custom:sms-xml@" in (a.get("locator") or "")]
    assert len(msgs4) == 2 and all("@v3:" in a["locator"] for a in msgs4)
    # audit trail names version + sha256
    au = cl.get(f"/api/cases/{cid}/audit", params={"page_size": 500}).json()
    rows = au.get("items", au if isinstance(au, list) else [])
    runs = [x for x in rows if x.get("action") == "custom_artifacts.run"]
    assert runs and all("sha256" in json.dumps(x.get("detail")) for x in runs)
    # clear removes them, comms included
    cl.post(f"/api/cases/{cid}/custom-artifacts/case/sms-xml/clear")
    assert not [a for a in arts_of(cl, cid, "chat.message") if "custom:sms-xml@" in (a.get("locator") or "")]


def test_plugin_disabled_by_default_and_audited(env):
    cl, cid = env["cl"], env["c"]
    d = {"id": "fict-plugin", "name": "Fict plugin", "kind": "python", "match": {"name": ["*.fict"]}, "code": PLUGIN,
         "enabled": True}
    saved = cl.post(f"/api/cases/{cid}/custom-artifacts", json={"definition": d}, headers=H).json()["definition"]
    assert saved["enabled"] is False                               # cannot be enabled by saving
    j = cl.post(f"/api/cases/{cid}/custom-artifacts/run", json={"definition_ids": ["case:fict-plugin"]}).json()
    job = wait_job(cl, cid, j["job_id"])
    assert "not enabled" in job["message"] and not arts_of(cl, cid, "custom.fict-plugin")
    item = cl.post(f"/api/cases/{cid}/custom-artifacts/candidates", json={"definition": saved}).json()["items"][0]
    r = cl.post(f"/api/cases/{cid}/custom-artifacts/test", json={"definition": saved, "item_id": item["item_id"]})
    assert r.status_code == 403
    r = cl.post(f"/api/cases/{cid}/custom-artifacts/case/fict-plugin/enable", json={"enabled": True, "ack": "yes"})
    assert r.status_code == 403
    r = cl.post(f"/api/cases/{cid}/custom-artifacts/case/fict-plugin/enable",
                json={"enabled": True, "ack": D.PLUGIN_ACK_TEXT}, headers=H)
    assert r.status_code == 200 and r.json()["plugin_ack"]["code_sha256"] == saved["code_sha256"]
    j = cl.post(f"/api/cases/{cid}/custom-artifacts/run", json={"definition_ids": ["case:fict-plugin"]}).json()
    assert wait_job(cl, cid, j["job_id"])["status"] == "done"
    a = arts_of(cl, cid, "custom.fict-plugin")
    assert len(a) == 2
    au = cl.get(f"/api/cases/{cid}/audit", params={"page_size": 500}).json()
    rows = au.get("items", au if isinstance(au, list) else [])
    en = [x for x in rows if x.get("action") == "custom_artifacts.enable"]
    assert en and saved["code_sha256"] in json.dumps(en[0].get("detail"))
    # changing the code disables the plugin again
    saved["code"] = PLUGIN + "\n# edited\n"
    s2 = cl.post(f"/api/cases/{cid}/custom-artifacts", json={"definition": {**saved, "enabled": True}}).json()["definition"]
    assert s2["enabled"] is False and "plugin_ack" not in s2


def test_export_import_roundtrip(env):
    cl, cid = env["cl"], env["c"]
    r = cl.get(f"/api/cases/{cid}/custom-artifacts/export", params={"ids": "library:example-upi-sms"})
    assert r.status_code == 200 and "attachment" in r.headers["content-disposition"]
    b = r.json()
    assert b["definitions"][0]["enabled"] is False and b["sha256"]["example-upi-sms"]
    imp = cl.post(f"/api/cases/{cid}/custom-artifacts/import", json={"text": r.text, "scope": "case"}).json()
    assert imp["imported"][0]["integrity"] == "verified"
    again = cl.post(f"/api/cases/{cid}/custom-artifacts/import", json={"text": r.text, "scope": "case"}).json()
    assert again["errors"] and not again["imported"]
    tampered = json.loads(r.text)
    tampered["definitions"][0]["outputs"][0]["title"] = "x"
    t = cl.post(f"/api/cases/{cid}/custom-artifacts/import",
                json={"text": json.dumps(tampered), "scope": "case", "overwrite": True}).json()
    assert t["imported"][0]["integrity"] == "MISMATCH"


def test_analyse_hook_with_exported_bundle(files, tmp_path, monkeypatch):
    """analyse() applies an exported definitions bundle after the built-in parsers (worker-side hook)."""
    from analyser.extract import analyse, sniff
    p = files / "calllog.db"
    data = p.read_bytes()

    def op():
        return open(p, "rb")
    ti = sniff(data[:65536], "calllog.db", op)
    a0 = analyse(op, "calllog.db", len(data), ti)
    assert not [x for x in a0.artifacts if (x.get("locator") or "").startswith("custom:")]      # no bundle: no-op
    b = tmp_path / "bundle.json"
    b.write_text(json.dumps({"definitions": [{**ex("example-android-calllog"), "scope": "library"}]}), encoding="utf-8")
    monkeypatch.setenv("ANALYSER_CUSTOM_ARTIFACTS", str(b))
    a = analyse(op, "calllog.db", len(data), ti)
    calls = [x for x in a.artifacts if x["type"] == "custom.android.call"]
    assert len(calls) == 3 and any(x["type"] == "db.table" for x in a.artifacts)        # built-in parse kept
    assert a.meta["custom_artifacts"][0]["artifacts"] == 3 and len([c for c in a.comms if c["channel"] == "call"]) == 3
    assert any(e["type"] == "phone" for e in a.entities)
