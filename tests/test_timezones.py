"""Device-local timestamps: time basis, per-evidence time zone, recompute, Windows-name mapping, report labels."""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import pathlib
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from analyser.api.app import create_app
from analyser.core import timezones as tzs
from analyser.core.case import Case
from analyser.extract import media
from analyser.extract.model import AnalyseOptions
from analyser.extract.parsers.chats import parse_telegram, parse_whatsapp

ROOT = pathlib.Path(__file__).resolve().parents[1]


def utc(*a) -> float:
    return dt.datetime(*a, tzinfo=dt.timezone.utc).timestamp()


def jpeg(dto: str, off: str | None = None) -> bytes:
    im = Image.new("RGB", (16, 16), (200, 30, 30))
    ex = Image.Exif()
    ex[0x010F] = "TestCam"
    sub = ex.get_ifd(0x8769)
    sub[0x9003] = dto
    if off:
        sub[0x9011] = off
    b = io.BytesIO()
    im.save(b, "JPEG", exif=ex)
    return b.getvalue()


CHAT = ("12/04/2024, 21:05 - Ravi: meet at the station\n"
        "12/04/2024, 21:07 - Anil: ok\n"
        "13/04/2024, 09:15 - Ravi: <Media omitted>\n")


# ------------------------------------------------------------------------------------------------ unit
def test_windows_names_map_to_iana():
    assert tzs.windows_to_iana("India Standard Time") == "Asia/Kolkata"       # CLDR legacy Asia/Calcutta canonicalised
    assert tzs.windows_to_iana("GMT Standard Time") == "Europe/London"
    assert tzs.windows_to_iana("Pacific Standard Time") == "America/Los_Angeles"
    assert tzs.windows_to_iana("W. Europe Standard Time") == "Europe/Berlin"
    assert tzs.windows_to_iana("india standard time") == "Asia/Kolkata"
    assert tzs.windows_to_iana("No Such Zone") is None
    assert tzs.normalise_zone("India Standard Time") == "Asia/Kolkata"
    assert tzs.normalise_zone("+5:30") == "UTC+05:30" and tzs.normalise_zone("Z") == "UTC"
    assert tzs.normalise_zone("Mars/Olympus") is None
    from analyser.core.windows_zones import WINDOWS_TO_IANA
    assert len(WINDOWS_TO_IANA) > 130
    for w in WINDOWS_TO_IANA:                                  # every mapped zone resolves with zoneinfo/tzdata
        assert tzs.zone(tzs.windows_to_iana(w)) is not None, w
    assert (ROOT / "analyser" / "data" / "CLDR_LICENSE.txt").read_text(encoding="utf-8").startswith("UNICODE LICENSE")


def test_whatsapp_local_unknown_then_ist():
    arts, comms, meta = parse_whatsapp(CHAT, "WhatsApp Chat with Anil.txt")
    d = arts[0]["data"]
    assert d["ts_raw"] == "12/04/2024, 21:05" and d["ts_local"] == "2024-04-12T21:05:00"
    assert d["time_basis"] == "local_unknown" and arts[0]["ts"] == utc(2024, 4, 12, 21, 5)
    assert meta["time_basis"] == "local_unknown"
    ts, note = tzs.local_to_epoch(tzs.parse_local(d["ts_local"]), "Asia/Kolkata")
    assert ts == utc(2024, 4, 12, 15, 35) and note is None


def test_dst_edges_europe_london():
    # spring forward 2024-03-31 01:00 GMT -> 02:00 BST: 01:30 does not exist
    ts, note = tzs.local_to_epoch(dt.datetime(2024, 3, 31, 1, 30), "Europe/London")
    assert ts == utc(2024, 3, 31, 1, 30) and "does not exist" in note
    # fall back 2024-10-27 02:00 BST -> 01:00 GMT: 01:30 happens twice, earlier (BST) used
    ts, note = tzs.local_to_epoch(dt.datetime(2024, 10, 27, 1, 30), "Europe/London")
    assert ts == utc(2024, 10, 27, 0, 30) and "ambiguous" in note and "UTC+01:00" in note
    assert tzs.local_to_epoch(dt.datetime(2024, 7, 1, 12, 0), "Europe/London") == (utc(2024, 7, 1, 11, 0), None)
    assert tzs.local_to_epoch(dt.datetime(2024, 1, 15, 12, 0), "Europe/London") == (utc(2024, 1, 15, 12, 0), None)
    assert tzs.local_to_epoch(dt.datetime(2024, 3, 31, 2, 30), "Europe/London")[0] == utc(2024, 3, 31, 1, 30)


def test_exif_offset_detected_and_unknown():
    r = media.extract_image(io.BytesIO(jpeg("2024:04:12 21:05:00", "+05:30")), "a.jpg", AnalyseOptions())
    m = r["meta"]
    assert r["doc_time"] == utc(2024, 4, 12, 15, 35)
    assert m["time_basis"] == "local_detected" and m["time_zone"] == "UTC+05:30" and m["time_zone_source"] == "record"
    assert m["doc_time_raw"] == "2024:04:12 21:05:00 +05:30" and m["doc_time_local"] == "2024-04-12T21:05:00"
    r = media.extract_image(io.BytesIO(jpeg("2024:04:12 21:05:00")), "b.jpg", AnalyseOptions())
    assert r["doc_time"] == utc(2024, 4, 12, 21, 5) and r["meta"]["time_basis"] == "local_unknown"
    assert "time_zone" not in r["meta"]


def test_telegram_unixtime_is_utc():
    obj = {"name": "C", "type": "personal_chat", "id": 1, "messages": [
        {"id": 1, "type": "message", "date": "2024-04-12T21:05:00", "date_unixtime": "1712936100", "from": "A",
         "text": "hi"},
        {"id": 2, "type": "message", "date": "2024-04-12T21:06:00", "from": "A", "text": "local only"}]}
    arts, *_ = parse_telegram(obj, "result.json")
    assert arts[0]["data"]["time_basis"] == "utc" and arts[0]["data"]["ts_raw"] == "1712936100"
    assert arts[1]["data"]["time_basis"] == "local_unknown" and arts[1]["data"]["ts_local"] == "2024-04-12T21:06:00"


def test_zones_for_exif_offsets():
    z = tzs.zones_for_offsets([(utc(2024, 7, 1, 12), 60), (utc(2024, 1, 1, 12), 0)])
    assert z[0] == "Europe/London" and "Asia/Kolkata" not in z
    assert "Asia/Kolkata" in tzs.zones_for_offsets([(utc(2024, 7, 1, 12), 330)])


# ------------------------------------------------------------------------------------------------ ingested case
@pytest.fixture(scope="module")
def tz_case(tmp_path_factory):
    src = tmp_path_factory.mktemp("tzsrc") / "phone"
    (src / "WhatsApp").mkdir(parents=True)
    (src / "WhatsApp" / "WhatsApp Chat with Anil.txt").write_text(CHAT, encoding="utf-8")
    (src / "DCIM").mkdir()
    (src / "DCIM" / "IMG_0001.jpg").write_bytes(jpeg("2024:04:12 21:05:00"))                 # no offset
    (src / "DCIM" / "IMG_0002.jpg").write_bytes(jpeg("2024:04:12 22:00:00", "+05:30"))       # offset stated
    (src / "DCIM" / "IMG_0003.jpg").write_bytes(jpeg("2024:04:13 08:00:00", "+05:30"))
    ws = tmp_path_factory.mktemp("tz_ws")

    def cli(*args):
        r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True,
                           timeout=600)
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
        return r.stdout
    cid = cli("create-case", "--workspace", str(ws), "--name", "TZ Test").strip().splitlines()[-1]
    cli("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src), "--custodian", "Ravi", "--no-ocr")
    return str(ws), cid


def _chat(case):
    rows = case.db.execute("SELECT a.id, a.ts, a.data FROM artifacts a WHERE a.type='chat.message' ORDER BY a.id").fetchall()
    return [(r[0], r[1], json.loads(r[2])) for r in rows]


def test_api_evidence_timezone_recompute(tz_case):
    ws, cid = tz_case
    with TestClient(create_app(ws)) as cl:
        g = cl.get(f"/api/cases/{cid}/evidence/1/timezone").json()
        assert g["setting"] is None
        assert g["counts"]["artifacts"]["local_unknown"] == 3
        assert g["counts"]["items"].get("local_detected") == 2
        exif = [s for s in g["suggestions"] if s["source"] == "detected"]
        assert exif and exif[0]["tz_name"] == "UTC+05:30" and exif[0]["detail"]["pictures"] == 2
        assert "Asia/Kolkata" in exif[0]["detail"]["candidates"]

        assert cl.put(f"/api/cases/{cid}/evidence/1/timezone", json={"tz_name": "Mars/Base"}).status_code == 400
        r = cl.put(f"/api/cases/{cid}/evidence/1/timezone?wait=1", json={"tz_name": "India Standard Time"}).json()
        assert r["setting"]["tz_name"] == "Asia/Kolkata" and r["setting"]["source"] == "examiner"
        res = r["result"]
        assert res["artifacts_changed"] == 3 and res["items_changed"] == 2       # chat file + offset-less picture
        assert res["counts_before"]["artifacts"]["local_unknown"] == 3
        assert res["counts_after"]["artifacts"]["local_assumed"] == 3

    case = Case(os.path.join(ws, cid + ".case"))
    try:
        msgs = _chat(case)
        assert msgs[0][1] == utc(2024, 4, 12, 15, 35)
        d = msgs[0][2]
        assert d["ts"] == msgs[0][1] and d["ts_raw"] == "12/04/2024, 21:05" and d["time_basis"] == "local_assumed"
        assert d["time_zone"] == "Asia/Kolkata" and d["time_zone_source"] == "evidence"
        assert case.db.execute("SELECT ts FROM comms WHERE artifact_id=?", (msgs[0][0],)).fetchone()[0] == msgs[0][1]
        chat_item = case.db.execute("SELECT doc_time, meta FROM items WHERE name LIKE 'WhatsApp Chat%'").fetchone()
        assert chat_item[0] == utc(2024, 4, 12, 15, 35)
        assert json.loads(chat_item[1])["first_message"] == "2024-04-12T15:35:00Z"
        pics = {r[0]: (r[1], json.loads(r[2])) for r in case.db.execute(
            "SELECT name, doc_time, meta FROM items WHERE name LIKE 'IMG_%'")}
        assert pics["IMG_0001.jpg"][0] == utc(2024, 4, 12, 15, 35)
        assert pics["IMG_0001.jpg"][1]["doc_time_raw"] == "2024:04:12 21:05:00"
        assert pics["IMG_0002.jpg"][0] == utc(2024, 4, 12, 16, 30)                     # own offset, untouched
        assert pics["IMG_0002.jpg"][1]["time_zone_source"] == "record"
        audits = [json.loads(x[0]) for x in case.db.execute(
            "SELECT detail FROM audit WHERE action='timezone.recompute' ORDER BY id")]
        assert audits[-1]["artifacts_changed"] == 3 and audits[-1]["counts_after"]["artifacts"]["local_assumed"] == 3
        assert case.db.execute("SELECT COUNT(*) FROM audit WHERE action='evidence.timezone.set'").fetchone()[0] == 1

        # idempotent: same zone again changes nothing
        from analyser.features import timezones as ftz
        again = ftz.recompute(case.db, 1, "Asia/Kolkata", "examiner")
        assert again["artifacts_changed"] == 0 and again["items_changed"] == 0 and again["artifacts_unchanged"] == 3
        # a different zone, then back: exact round trip
        ftz.recompute(case.db, 1, "Europe/London", "examiner")
        assert _chat(case)[0][1] == utc(2024, 4, 12, 20, 5)
        ftz.recompute(case.db, 1, None)
        m0 = _chat(case)[0]
        assert m0[1] == utc(2024, 4, 12, 21, 5) and m0[2]["time_basis"] == "local_unknown" and "time_zone" not in m0[2]
        ftz.recompute(case.db, 1, "Asia/Kolkata", "examiner")
        assert _chat(case)[0][1] == utc(2024, 4, 12, 15, 35)
        case.db.commit()
    finally:
        case.close()

    with TestClient(create_app(ws)) as cl:
        lst = cl.get(f"/api/cases/{cid}/timezones").json()["evidence"]
        assert lst[0]["setting"]["tz_name"] == "Asia/Kolkata" and lst[0]["local_unknown"] == 0
        assert cl.put(f"/api/cases/{cid}/timezone", json={"tz_name": "Asia/Kolkata"}).json()["tz_name"] == "Asia/Kolkata"
        assert cl.get(f"/api/cases/{cid}/timezone").json()["tz_name"] == "Asia/Kolkata"
        assert cl.put(f"/api/cases/{cid}/timezone", json={"tz_name": "UTC"}).json()["tz_name"] == "UTC"
        z = cl.get("/api/timezones/zones").json()
        assert "Asia/Kolkata" in z["zones"] and z["windows"]["India Standard Time"] == "Asia/Kolkata"


def test_registry_suggestion_is_suggest_only_by_default(tmp_path):
    from analyser.features import timezones as ftz
    from analyser.ingest import add_evidence
    case = Case.create(str(tmp_path), "Reg")
    src = tmp_path / "src"
    src.mkdir()
    ev, _job = add_evidence(case, str(src), "PC", None, {}, "t")
    iid = case.db.execute("SELECT id FROM items WHERE evidence_id=?", (ev,)).fetchone()[0]
    tz = {"key_name": "India Standard Time", "standard_name": "India Standard Time", "bias_minutes": -330,
          "utc_offset": "UTC+05:30", "iana_guess": "Asia/Kolkata"}
    case.db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data) VALUES (?,?,?,?,?,?)",
                    (iid, "win.system", "Windows", None, "Time zone", json.dumps({"kind": "timezone", "timezone": tz})))
    loc = {"ts": utc(2024, 4, 12, 21, 5), **tzs.stamp("2024-04-12 21:05", dt.datetime(2024, 4, 12, 21, 5),
                                                    tzs.LOCAL_UNKNOWN)}
    case.db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data) VALUES (?,?,?,?,?,?)",
                    (iid, "chat.message", "Chat", loc["ts"], "x", json.dumps(loc)))
    case.db.commit()
    s = ftz.suggestions(case.db, ev)
    assert s[0]["source"] == "registry" and s[0]["tz_name"] == "Asia/Kolkata" and "India Standard Time" in s[0]["reason"]
    # default policy: suggest only — nothing is applied until the examiner confirms
    assert ftz.on_ingest_finalise(case, "tester") is None
    assert ftz.get_setting(case.db, ev) is None
    # lab SOP may enable automatic application
    ftz.AUTO_APPLY_REGISTRY_TZ = True
    try:
        out = ftz.on_ingest_finalise(case, "tester")
    finally:
        ftz.AUTO_APPLY_REGISTRY_TZ = False
    case.db.commit()
    assert out[str(ev)]["artifacts_changed"] == 1
    st = ftz.get_setting(case.db, ev)
    assert st["source"] == "registry" and st["basis"] == "local_detected"
    d = json.loads(case.db.execute("SELECT data FROM artifacts WHERE type='chat.message'").fetchone()[0])
    assert d["time_basis"] == "local_detected" and d["ts"] == utc(2024, 4, 12, 15, 35)
    assert ftz.on_ingest_finalise(case, "tester") is None                     # nothing left to do
    case.close()


def test_report_labels_basis():
    from analyser.features.report_render.model import _Builder as ReportModel
    m = ReportModel.__new__(ReportModel)
    m.tz, m.tz_label = tzs.zone("Asia/Kolkata"), "Asia/Kolkata"
    t = utc(2024, 4, 12, 15, 35)
    unk = {"ts_raw": "12/04/2024, 21:05", "ts_local": "2024-04-12T21:05:00", "time_basis": "local_unknown"}
    assumed = {**unk, "time_basis": "local_assumed", "time_zone": "Asia/Kolkata", "time_zone_source": "evidence"}
    assert m.human_rec(t, {"time_basis": "utc"}) == "12 Apr 2024, 21:05 UTC+05:30"
    assert m.human_rec(t, unk).endswith("(device local time, zone unknown)")
    assert "Asia/Kolkata (assumed)" in m.human_rec(t, assumed)
    assert m.utc_rec(t, assumed) == ("2024-04-12 15:35:00 UTC [as recorded: 12/04/2024, 21:05; converted from device "
                                     "local time with Asia/Kolkata (assumed)]")
    rows = m.record_rows({"type": "chat.message", "ts": t, "title": "x", "locator": "line=1",
                          "data": {"text": "hi", **assumed}})
    kv = {r["k"]: r["v"] for r in rows}
    assert kv["Record time"] == "2024-04-12 15:35:00 UTC" and kv["Time as recorded"] == "12/04/2024, 21:05"
    assert "examiner" in kv["Time basis"] and "Ts raw" not in kv and "Time basis" in kv
