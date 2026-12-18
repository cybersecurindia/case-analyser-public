"""Cellebrite UFDR import: report.xml parsing (every model family), container expansion with original device paths,
stored-hash checks, deleted flags, attachment links, conversations / comms / locations integration, phone API and a
200 MB streaming memory bound. Fixtures are SYNTHETIC (tests/fixtures/ufdr/make_ufdr.py, fictional data)."""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import textwrap
import zipfile

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.extract import AnalyseOptions, analyse, sniff
from analyser.extract.parsers.ufdr import iter_report, parse_time
from analyser.extract.parsers.ufdr.models import parse_duration
from analyser.ingest.containers import ChildSink, Source
from analyser.ingest.logical.ufdr import expand_ufdr
from analyser.ingest.options import normalise_options

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests", "fixtures", "ufdr"))
import make_ufdr as M  # noqa: E402


def _analyse_report(xml: str | bytes):
    data = xml.encode("utf-8") if isinstance(xml, str) else xml
    ti = sniff(data[:65536], "report.xml", lambda: io.BytesIO(data))
    return analyse(lambda: io.BytesIO(data), "report.xml", len(data), ti, AnalyseOptions(ocr=False))


@pytest.fixture(scope="module")
def rep():
    return _analyse_report(M.report_xml())


def _by(a, typ):
    return [x for x in a.artifacts if x["type"] == typ]


def _one(a, model_id):
    return next(x for x in a.artifacts if x["locator"].endswith(f";id={model_id}"))


# ------------------------------------------------------------------ values
def test_time_and_duration_values():
    ts, st = parse_time("2024-03-05T10:00:00.000+05:30")
    assert ts == 1709613000.0 and st["time_basis"] == "utc" and st["time_zone"] == "UTC+05:30"
    ts2, st2 = parse_time("2024-03-06T12:00:00Z")
    assert ts2 == 1709726400.0 and st2["time_basis"] == "utc"
    ts3, st3 = parse_time("3/5/2024 4:30:00 AM(UTC+0)")
    assert ts3 == 1709613000.0 and st3["ts_raw"].startswith("3/5/2024")
    _ts4, st4 = parse_time("2024-03-05T10:00:00")
    assert st4["time_basis"] == "local_unknown"
    assert parse_time("") == (None, {}) and parse_time("garbage")[0] is None
    assert parse_duration("00:03:25") == 205 and parse_duration("1.02:00:00") == 93600 and parse_duration("12") == 12


# ------------------------------------------------------------------ models
def test_device_profile_and_extraction_details(rep):
    assert rep.status is None and rep.meta["parser"] == "ufdr-report"
    dev = rep.artifacts[0]
    assert dev["type"] == "phone.device" and dev["locator"].startswith("ufdr:Project;id=")
    d = dev["data"]
    assert d["make"] == "Samsung" and d["model"] == "SM-A515F" and d["os_version"] == "Android 12"
    assert d["imei"] == ["356938035643809", "356938035643817"] and d["imsi"] == ["234150999999999"]
    assert d["phone_numbers"] == [M.OWNER] and d["iccid"] == ["8944000000000000001"]
    assert d["extraction_types"] == ["Logical", "FileSystem"] and d["tool_version"] == "7.60.0.88"
    assert d["examiner"] == "SI A. Marlow" and d["case_information"]["Case Number"] == "CR-0099/2024"
    assert d["extraction_start"] == parse_time("2024-03-10T14:22:05.000+05:30")[0] == dev["ts"]
    assert d["tagged_files"] == 5 and d["tagged_files_deleted"] == 1
    assert "IMEI 356938035643809" in dev["title"] and "SM-A515F" in rep.text


def test_every_model_family(rep):
    counts = rep.meta["ufdr"]["artifacts"]
    assert counts == {"calendar.event": 1, "chat.message": 9, "contact": 3, "media.gps": 2, "note": 1,
                      "phone.account": 1, "phone.app": 2, "phone.call": 3, "phone.cookie": 1, "phone.email": 1,
                      "phone.event": 1, "phone.record": 1, "phone.wifi": 1, "web.bookmark": 1, "web.search": 1,
                      "web.visit": 1}
    for a in rep.artifacts:     # provenance: model type + id on every record
        assert a["locator"].startswith("ufdr:") and a["data"]["ufdr_id"] and a["data"]["ufdr_model"]
    c = _one(rep, "ct1")["data"]
    assert c["name"] == "Tilly Ashdown" and c["phones"] == ["+44 7700 900456"] and \
        c["emails"] == ["tilly.ashdown@example.org"]
    out = _one(rep, "call1")["data"]
    assert out["direction"] == "out" and out["duration_s"] == 205 and out["number"] == "+447700900456"
    wa = _one(rep, "call2")["data"]
    assert wa["direction"] == "in" and wa["video"] is True and wa["app"] == "WhatsApp"
    assert _one(rep, "call3")["data"]["direction"] == "missed"
    em = _one(rep, "em1")["data"]
    assert em["subject"] == "Invoice 2291" and em["to"] == ["Ravi Kestrel (ravi.kestrel@example.net)"]
    assert _one(rep, "cal1")["data"]["location"] == "Canal Street depot"
    loc = _one(rep, "loc1")
    assert loc["data"]["lat"] == pytest.approx(28.6139) and loc["data"]["alt"] == 216 and loc["ts"]
    assert _one(rep, "vp1")["data"]["url"] == "https://example.com/tracking/123"
    assert _one(rep, "si1")["data"]["query"].startswith("canal street")
    assert _one(rep, "bm1")["data"]["folder"] == "Mobile bookmarks"
    assert _one(rep, "ck1")["data"]["domain"] == ".example.com"
    app = _one(rep, "app1")["data"]
    assert app["identifier"] == "com.whatsapp" and app["version"] == "2.24.5.76"
    assert _one(rep, "wf1")["data"]["ssid"] == "CanalCafe_Guest"
    assert _one(rep, "ua1")["data"]["username"] == "ravi.kestrel@example.net"
    assert _one(rep, "n1")["data"]["text"] == "tape, gloves, bag"
    assert _one(rep, "dev1")["data"]["event"] == "Screen unlocked"
    gen = _one(rep, "af1")["data"]          # unknown model type kept generically
    assert gen["ufdr_model"] == "Autofill" and gen["fields"]["Value"] == "ZZ1 1ZZ"


def test_messages_chats_and_attachments(rep):
    msgs = {x["data"]["ufdr_id"]: x["data"] for x in _by(rep, "chat.message")}
    assert msgs["sms1"]["direction"] == "in" and msgs["sms2"]["direction"] == "out"
    assert msgs["sms1"]["chat"] == msgs["sms2"]["chat"] and msgs["sms1"]["app"] == "SMS"
    assert msgs["wm1"]["chat"] == "Bram Okonkwo-Hale" and msgs["wm1"]["chat_type"] == "personal_chat"
    assert msgs["wm2"]["direction"] == "out" and msgs["wm2"]["attachment"] == ["IMG-20240305-WA0001.jpg"]
    ref = msgs["wm2"]["attachment_refs"][0]
    assert ref["file_ids"] == [M.FILE_IDS["files/Image/IMG-20240305-WA0001.jpg"]]
    assert ref["local_path"] == "files/Image/IMG-20240305-WA0001.jpg"
    assert msgs["tm1"]["chat"] == "Friday run" and msgs["tm1"]["chat_type"] == "group"
    assert msgs["tm3"]["attachment"] == ["photo_0007.jpg"]
    chans = {(c["channel"]) for c in rep.comms}
    assert chans == {"call", "sms", "chat", "email"}
    owner_out = [c for c in rep.comms if c["sender"] == M.OWNER and c["channel"] == "chat"]
    assert {c["recipient"] for c in owner_out} >= {"+12025550147", "tg:5550001", "tg:5550002"}
    for c in rep.comms:   # comms point at their artifact
        assert rep.artifacts[c["artifact_index"]]["type"] in ("chat.message", "phone.call", "phone.email")


def test_deleted_records_are_labelled(rep):
    deleted = {x["data"]["ufdr_id"] for x in rep.artifacts if x["data"].get("deleted")}
    assert deleted == {"ct3", "call3", "sms3", "wm3", "loc2"} and rep.meta["ufdr"]["deleted_records"] == 5
    d = _one(rep, "sms3")
    assert d["title"].startswith("[Deleted]") and d["data"]["deleted_state"] == "Deleted"
    assert d["data"]["recovered_by"] == "extraction tool" and "not carved by the analyser" in d["data"]["recovered_note"]
    assert not _one(rep, "sms1")["data"].get("deleted")


def test_messages_inside_chat_before_chat_fields_are_buffered():
    xml = M.header() + ('<decodedData><modelType type="Chat"><model type="Chat" id="late" deleted_state="Intact">'
                        '<multiModelField name="Messages" type="InstantMessage">'
                        + M.model("InstantMessage", "x1", [M._v("Source", "Signal"), M._v("Body", "hi")])
                        + '</multiModelField>' + M._v("Name", "Late name") + '</model></modelType></decodedData>'
                        '</project>')
    a = _analyse_report(xml)
    m = _by(a, "chat.message")
    assert len(m) == 1 and m[0]["data"]["chat"] == "Late name" and m[0]["data"]["app"] == "Signal"


def test_non_cellebrite_xml_untouched():
    a = _analyse_report('<?xml version="1.0"?><project name="x"><item>hello world</item></project>')
    assert a.meta.get("parser") != "ufdr-report" and not a.artifacts


# ------------------------------------------------------------------ sniff + container
def test_sniff_ufdr(tmp_path):
    p = M.build(str(tmp_path / "x.ufdr"))
    data = open(p, "rb").read()
    assert sniff(data[:65536], "x.ufdr", lambda: io.BytesIO(data)).container == "ufdr"
    assert sniff(data[:65536], "renamed.zip", lambda: io.BytesIO(data)).container == "ufdr"
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("report.xml", "<report><x/></report>")
    plain = b.getvalue()
    assert sniff(plain[:65536], "other.zip", lambda: io.BytesIO(plain)).container == "zip"


def _expand(path, tmp_path):
    opts = normalise_options({})
    sink = ChildSink(str(tmp_path), opts, opts["max_expand_bytes"], os.path.getsize(path))
    expand_ufdr(Source(path=path), sink)
    return sink


def test_expander_device_paths_times_and_hash_check(tmp_path):
    p = M.build(str(tmp_path / "x.ufdr"))
    sink = _expand(p, tmp_path)
    ch = {c["member"]: c for c in sink.children}
    assert sink.children[0]["member"] == "report.xml"
    wa = ch["data/media/0/WhatsApp/Media/WhatsApp Images/IMG-20240305-WA0001.jpg"]
    assert wa["meta"]["ufdr_hash_check"] == "match" and wa["meta"]["ufdr_local_path"] == \
        "files/Image/IMG-20240305-WA0001.jpg"
    assert wa["mtime"] == parse_time("2024-03-05T09:15:10.000+05:30")[0] and wa["ctime"] and wa["atime"]
    bad = ch["data/media/0/Telegram/Telegram Images/photo_0007.jpg"]
    assert bad["meta"]["ufdr_hash_check"] == "mismatch" and bad["content_status"] == "corrupt"
    assert "SHA256 recorded" in bad["content_detail"]
    assert ch["data/media/0/Documents/notes_backup.txt"]["meta"]["ufdr_hash_check"] == "not_stored"
    assert ch["data/media/0/WhatsApp/Media/WhatsApp Images/IMG-20240306-WA0002.jpg"]["meta"]["ufdr_deleted"] == \
        "Deleted"
    assert "files/Image/thumb_unlisted.jpg" in ch and "Samsung GSM_SM-A515F Galaxy A51.ufd" in ch
    s = sink.item_meta["ufdr"]
    assert s["hash_check"] == {"match": 3, "mismatch": 1, "not_stored": 1} and s["mapped_to_device_path"] == 5
    assert s["kept_zip_path"] == 2 and s["deleted_files"] == 1
    sink.cleanup()


# ------------------------------------------------------------------ ingest + API
def _run(*args):
    r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True,
                       timeout=600)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
    return r.stdout


@pytest.fixture(scope="module")
def ucase(tmp_path_factory):
    base = tmp_path_factory.mktemp("ufdr")
    src = base / "src"
    (src / "Phone").mkdir(parents=True)
    M.build(str(src / "Phone" / "Kestrel_A51.ufdr"))
    # the same report delivered as an extracted folder (report.xml + files/)
    folder = src / "Extracted report"
    folder.mkdir()
    with zipfile.ZipFile(src / "Phone" / "Kestrel_A51.ufdr") as z:
        for n in z.namelist():
            if n == "report.xml" or n.startswith("files/"):
                z.extract(n, folder)
    ws = base / "ws"
    cid = _run("create-case", "--workspace", str(ws), "--name", "UFDR Test").strip().splitlines()[-1]
    _run("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src), "--custodian", "Ravi Kestrel",
         "--no-ocr")
    return str(ws), cid


def _devices(cl, cid):
    devs = cl.get(f"/api/cases/{cid}/phone/devices").json()["items"]
    ufdr = next(d for d in devs if d["container_item_id"])
    folder = next(d for d in devs if not d["container_item_id"])
    return ufdr, folder


def test_phone_devices_files_and_hashes(ucase):
    ws, cid = ucase
    with TestClient(create_app(ws)) as cl:
        ufdr, folder = _devices(cl, cid)
        assert ufdr["device"]["model"] == "SM-A515F" and ufdr["container_name"] == "Kestrel_A51.ufdr"
        assert ufdr["files"] == {"total": 5, "found": 5, "hash_match": 3, "hash_mismatch": 1, "hash_not_stored": 1,
                                 "missing": 0}
        assert ufdr["attachments"] == {"linked": 3, "unlinked": 0} and ufdr["deleted_records"] == 5
        assert ufdr["counts"]["chat.message"] == 9 and ufdr["timeline"]
        f = cl.get(f"/api/cases/{cid}/phone/{ufdr['report_item_id']}/files", params={"check": "mismatch"}).json()
        assert f["total"] == 1 and f["facets"]["match"] == 3
        row = f["items"][0]
        assert row["device_path"].endswith("photo_0007.jpg") and row["recorded_sha256"] != row["computed_sha256"]
        assert row["basis"] == "device_path"
        it = cl.get(f"/api/cases/{cid}/items/{row['item_id']}").json()
        assert it["status"] == "corrupt"
        # folder delivery: files found through the report-relative Local Path
        assert folder["files"]["found"] == 5 and folder["files"]["hash_mismatch"] == 1
        ff = cl.get(f"/api/cases/{cid}/phone/{folder['report_item_id']}/files").json()["items"]
        assert {x["basis"] for x in ff} == {"local_path"} and folder["attachments"]["linked"] == 3
        audit = cl.get(f"/api/cases/{cid}/audit", params={"page_size": 500}).json()
        rows = audit.get("items", audit) if isinstance(audit, dict) else audit
        assert any(r.get("action") == "phone.finalise" for r in rows)


def test_phone_records_calls_and_attachment_links(ucase):
    ws, cid = ucase
    with TestClient(create_app(ws)) as cl:
        ufdr, _ = _devices(cl, cid)
        rid = ufdr["report_item_id"]
        calls = cl.get(f"/api/cases/{cid}/phone/{rid}/calls").json()
        assert calls["total"] == 3
        tilly = next(x for x in calls["per_contact"] if x["number"] == "+447700900456")
        assert tilly["out"] == 1 and tilly["missed"] == 1 and tilly["duration_s"] == 205
        dele = cl.get(f"/api/cases/{cid}/phone/{rid}/records", params={"deleted": True}).json()
        assert dele["total"] == 5
        apps = cl.get(f"/api/cases/{cid}/phone/{rid}/records", params={"tab": "apps"}).json()
        assert {x["data"]["identifier"] for x in apps["items"]} == {"com.whatsapp", "org.telegram.messenger"}
        msgs = cl.get(f"/api/cases/{cid}/phone/{rid}/records", params={"tab": "messages", "q": "Sending"}).json()
        m = msgs["items"][0]
        assert m["linked_items"][0]["name"] == "IMG-20240305-WA0001.jpg" and m["linked_items"][0]["basis"] == "file_id"
        att = cl.get(f"/api/cases/{cid}/phone/artifacts/{m['artifact_id']}/attachments").json()["items"]
        assert att[0]["vpath"].endswith("/WhatsApp Images/IMG-20240305-WA0001.jpg")
        assert cl.get(f"/api/cases/{cid}/phone/999999/records").status_code == 404


def test_conversations_comms_locations_integration(ucase):
    ws, cid = ucase
    with TestClient(create_app(ws)) as cl:
        ufdr, _ = _devices(cl, cid)
        rid = ufdr["report_item_id"]
        chats = cl.get(f"/api/cases/{cid}/phone/{rid}/conversations").json()["items"]
        names = {c["chat"] for c in chats}
        assert {"Bram Okonkwo-Hale", "Friday run"} <= names and len(chats) == 4
        wa = next(c for c in chats if c["chat"] == "Bram Okonkwo-Hale")
        msgs = cl.get(f"/api/cases/{cid}/conversations/{wa['key']}/messages").json()
        assert [m["direction"] for m in msgs["items"]] == ["in", "out", "out"]
        assert msgs["items"][1]["attachments"] == ["IMG-20240305-WA0001.jpg"] and msgs["platform"] == "whatsapp"
        conv = cl.get(f"/api/cases/{cid}/conversations").json()
        assert {"telegram", "whatsapp", "sms"} <= {c["platform"] for c in conv["items"]}
        loc = cl.get(f"/api/cases/{cid}/locations", params={"item_id": rid}).json()
        ufl = [x for x in loc["items"] if (x.get("locator") or "").startswith("ufdr:Location")]
        assert len(ufl) == 2 and any(x["lat"] == pytest.approx(28.6139) for x in ufl)
        assert any(x["source"] == "chat" for x in loc["items"])     # map link in a Telegram message
    import sqlite3
    db = [os.path.join(ws, d, "case.db") for d in os.listdir(ws) if os.path.exists(os.path.join(ws, d, "case.db"))][0]
    con = sqlite3.connect(db)
    ch = dict(con.execute("SELECT channel, COUNT(*) FROM comms c JOIN items i ON i.id = c.item_id "
                          "WHERE i.id = ? GROUP BY channel", (rid,)).fetchall())
    assert ch == {"call": 3, "sms": 3, "chat": 7, "email": 1}
    con.close()


# ------------------------------------------------------------------ large report: streaming memory bound
def test_200mb_report_streams_within_memory(tmp_path):
    p = str(tmp_path / "report.xml")
    n = M.write_big_report(p, 200 * 1024 * 1024)
    assert os.path.getsize(p) >= 200 * 1024 * 1024
    code = textwrap.dedent(f"""
        import resource, sys
        from analyser.extract.parsers.ufdr import iter_report
        from analyser.extract.parsers.ufdr.models import Ctx, convert
        base = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        ctx, msgs, arts = Ctx(), 0, 0
        with open({p!r}, "rb") as f:
            for ev in iter_report(f):
                if ev[0] == "message":
                    msgs += 1
                    if msgs % 10 == 0:
                        arts += len(convert(ev[1], ctx, ev[2])[0])
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        print(msgs, arts, base, peak)
    """)
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0, r.stderr[-3000:]
    msgs, arts, base, peak = map(int, r.stdout.split())
    assert msgs == n and arts == n // 10
    assert peak - base < 120 * 1024, (base, peak)      # KiB: far below the 200 MB document


@pytest.mark.skipif(shutil.which("true") is None, reason="posix")
def test_fixture_builder_cli(tmp_path):
    out = tmp_path / "s.ufdr"
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tests", "fixtures", "ufdr", "make_ufdr.py"), str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0 and zipfile.is_zipfile(out)
    with zipfile.ZipFile(out) as z:
        ids = [ev[1]["id"] for ev in iter_report(z.open("report.xml"), models=False) if ev[0] == "file"]
    assert ids == list(M.FILE_IDS.values())
