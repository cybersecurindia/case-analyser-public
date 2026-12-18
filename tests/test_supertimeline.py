"""Super timeline (analyser/features/supertimeline.py): event table build (incremental / full), MACB merge, filters,
keyset paging, ±N minutes pivot, density gaps / spikes, notes, CSV / XLSX / report. Synthetic data only."""
from __future__ import annotations

import csv
import json
import os
import time

import pytest
from fastapi.testclient import TestClient
from test_connections_provenance import T0, _art, _item, build_case

from analyser.api.app import create_app
from analyser.features import supertimeline as ST


@pytest.fixture()
def env(tmp_path):
    ids = build_case(tmp_path)
    case = ids["case"]
    # secondary times recorded inside a record; a device-local chat time; an implausible date; a folder
    ids["lnk2"] = _art(case, ids["file"], "win.lnk", T0 + 10, "Shortcut x",
                       {"target_path": r"C:\x.txt", "target_created": "2023-11-01T00:00:00Z"})
    ids["local"] = _art(case, ids["file"], "chat.message", T0 + 500, "local time msg",
                        {"text": "hi", "ts_raw": "14/11/2023 22:21", "time_basis": "local_unknown"}, "Chat")
    ids["old"] = _art(case, ids["file"], "log.event", 100.0, "epoch-ish", {}, "Log")
    case.db.commit()
    yield ids
    case.close()


def _all(con, f=None, page=3):
    out, cur = [], None
    while True:
        r = ST.events(con, f or {}, cur, "asc", page, with_total=False)
        out += r["items"]
        cur = r["next_cursor"]
        if not cur:
            return out


def test_build_macb_and_sources(env):
    case = env["case"]
    assert ST.status(case.db)["built"] is False
    res = ST.build(case)
    case.db.commit()
    assert res["full"] and res["total"] > 20
    con = case.db
    rows = [tuple(r) for r in con.execute("SELECT ts, etype, sub FROM st_events WHERE item_id = ? AND artifact_id IS "
                                          "NULL ORDER BY etype, ts", (env["file"],))]
    si = [(r[0], r[2]) for r in rows if r[1] == "fs.si"]
    fn = [(r[0], r[2]) for r in rows if r[1] == "fs.fn"]
    assert si == [(T0, "...B"), (T0 + 60, "M.C."), (T0 + 3600, ".A..")]
    assert fn == [(T0, "MACB")]
    # e-mail Date header; ADS has no times of its own; every timed artifact; secondary record time
    assert [tuple(r) for r in con.execute("SELECT etype FROM st_events WHERE item_id = ? AND artifact_id IS NULL",
                                          (env["mail"],))] == [("email.sent",)]
    assert not con.execute("SELECT 1 FROM st_events WHERE item_id = ? AND artifact_id IS NULL", (env["zone"],)).fetchall()
    n_art = con.execute("SELECT COUNT(*) FROM artifacts WHERE ts IS NOT NULL").fetchone()[0]
    assert con.execute("SELECT COUNT(*) FROM st_events WHERE artifact_id IS NOT NULL AND sub IS NULL").fetchone()[0] == n_art
    sec = [tuple(r) for r in con.execute("SELECT sub FROM st_events WHERE artifact_id = ? AND sub IS NOT NULL",
                                         (env["lnk2"],))]
    assert sec == [("target created (recorded in shortcut)",)]
    assert con.execute("SELECT basis FROM st_events WHERE artifact_id = ?", (env["local"],)).fetchone()[0] == "local_unknown"
    # folders flagged (excluded by default)
    assert con.execute("SELECT COUNT(*) FROM st_events WHERE flags & 2").fetchone()[0] >= 1
    assert all(not r["folder"] for r in _all(con))
    assert any(r["folder"] for r in _all(con, {"folders": True}))


def test_incremental_and_full_rebuild(env):
    case = env["case"]
    ST.build(case)
    total = ST.status(case.db)["total"]
    a = _art(case, env["file"], "web.visit", T0 + 99, "new visit", {"url": "https://n.example.test/"}, "Web History")
    case.db.commit()
    st = ST.status(case.db)
    assert st["stale"] and not st["needs_full"]
    r = ST.build(case)
    assert not r["full"] and r["total"] == total + 1
    assert ST.status(case.db)["stale"] is False
    # removed record -> full rebuild
    case.db.execute("DELETE FROM artifacts WHERE id = ?", (a,))
    case.db.commit()
    assert ST.status(case.db)["needs_full"]
    assert ST.build(case)["full"]
    # evidence time zone change -> full rebuild (derived UTC times change)
    case.db.execute("INSERT INTO evidence_tz(evidence_id, tz_name, source, set_at) VALUES (?, 'Asia/Kolkata', "
                    "'examiner', ?)", (env["pc"], time.time()))
    case.db.commit()
    assert "time zones" in ST.status(case.db)["reason"]
    # deterministic: same data -> same rows
    ST.build(case, full=True)
    one = case.db.execute("SELECT ts, etype, sub, item_id, artifact_id, basis, flags FROM st_events ORDER BY ts, id")
    one = [tuple(r) for r in one]
    ST.build(case, full=True)
    two = [tuple(r) for r in case.db.execute("SELECT ts, etype, sub, item_id, artifact_id, basis, flags FROM st_events "
                                             "ORDER BY ts, id")]
    assert one == two


def test_paging_filters_pivot(env):
    case = env["case"]
    ST.build(case)
    con = case.db
    full = ST.events(con, {}, page_size=500)
    allrows = full["items"]
    assert full["total"] == len(allrows)
    assert [(r["ts"], r["id"]) for r in allrows] == sorted((r["ts"], r["id"]) for r in allrows)
    assert [r["id"] for r in _all(con)] == [r["id"] for r in allrows]
    # backwards from a middle cursor gives the previous page
    p2 = ST.events(con, {}, ST.events(con, {}, page_size=4)["next_cursor"], "asc", 4)
    back = ST.events(con, {}, p2["prev_cursor"], "before", 4)
    assert [r["id"] for r in back["items"]] == [r["id"] for r in allrows[:4]]
    desc = ST.events(con, {}, None, "desc", 3)["items"]
    assert [r["id"] for r in desc] == [r["id"] for r in allrows[::-1][:3]]
    # type / evidence filters
    f = ST.normalise_filters({"types": "fs.si,fs.fn", "evidence": str(env["pc"])})
    rows = _all(con, f)
    assert rows and all(r["etype"] in ("fs.si", "fs.fn") and r["evidence_id"] == env["pc"] for r in rows)
    # pivot: +-2 minutes around the download event
    ev = con.execute("SELECT id FROM st_events WHERE artifact_id = ?", (env["download"],)).fetchone()[0]
    res = ST.events(con, ST.normalise_filters({"around": f"event:{ev}", "minutes": 2}), page_size=500)
    lo, hi = T0 - 5 - 120, T0 - 5 + 120
    want = [r["id"] for r in allrows if lo <= _epoch(r["ts"]) <= hi]
    assert [r["id"] for r in res["items"]] == want and res["window"]["event_id"] == ev
    row = next(r for r in res["items"] if r["artifact_id"] == env["download"])
    assert row["title"] == "plan.docx" and row["type_label"].startswith("web.download")
    with pytest.raises(ST._Bad):
        ST.normalise_filters({"around": "x", "minutes": "0"})


def _epoch(s):
    from analyser.features.report_render.common import to_epoch
    return to_epoch(s)


def test_density_gaps_spikes():
    hour = [{"t": f"2024-01-01T{h:02d}:00:00Z", "count": c} for h, c in
            enumerate([5, 4, 6, 5, 0, 0, 0, 0, 0, 5, 4, 300, 6, 5, 4, 5])]
    gaps, spikes = ST.analyse(hour, "hour", 3)
    assert gaps == [{"from": "2024-01-01T04:00:00Z", "to": "2024-01-01T09:00:00Z", "buckets": 5}]
    assert [s["t"] for s in spikes] == ["2024-01-01T11:00:00Z"]


def test_density_endpoint_and_summary(env):
    case = env["case"]
    for i in range(60):                      # a burst of activity in one minute
        _art(case, env["file"], "win.evtx.record", T0 + 7 * 86400 + i, f"burst {i}", {}, "Log")
    case.db.commit()
    ST.build(case)
    d = ST.density(case.db, {}, "day")
    assert d["bucket"] == "day" and sum(b["count"] for b in d["buckets"]) + d["out_of_range"] == \
        ST.events(case.db, {})["total"]
    assert any(b["by_group"].get("windows") for b in d["buckets"])
    s = ST.summary(case.db)
    keys = {t["key"]: t for t in s["types"]}
    assert keys["fs.fn"]["note"].startswith("NTFS $FILE_NAME") and keys["email.sent"]["count"] == 1
    pc = next(e for e in s["evidence"] if e["id"] == env["pc"])
    assert pc["basis"]["local_unknown"] == 1 and pc["implausible"]["before_1980"] == 1
    assert any("unknown zone" in n for n in pc["notes"]) and any("not measured" in n for n in pc["notes"])


def test_exports_and_report(env):
    case = env["case"]
    _art(case, env["file"], "log.event", T0 + 7, "=HYPERLINK(\"x\")", {}, "Log")
    case.db.commit()
    ST.build(case)
    res = ST.export_csv(case, {}, "tester")
    path = os.path.join(case.path, "exports", res["file"])
    with open(path, encoding="utf-8-sig") as fh:
        rows = list(csv.reader(fh))
    assert rows[0][0] == "Time (UTC)" and len(rows) - 1 == res["rows"] == ST.events(case.db, {})["total"]
    assert any(r[4] == "'=HYPERLINK(\"x\")" for r in rows[1:])        # formula text is neutralised
    audit = case.db.execute("SELECT detail FROM audit WHERE action = 'export.supertimeline'").fetchone()
    assert json.loads(audit[0])["sha256"] == res["sha256"]
    from analyser.features import xlsx_export as X
    spec = X.normalise({"kind": "supertimeline", "params": {"types": "fs.si"}})
    out = os.path.join(case.path, "exports", "st.xlsx")
    r = X.write_xlsx(case, spec, out, "tester")
    assert r["rows"] > 0 and any(s["name"] == "Super timeline" for s in r["sheets"])
    from analyser.features.report_render.model import build_model, normalise_settings
    s = normalise_settings({"include": {"supertimeline": {"types": ["fs.si", "web.download"], "max_rows": 5},
                                        "findings": False}})
    m = build_model(case, s, 1, time.time(), "tester")
    sec = next(x for x in m["sections"] if x["anchor"] == "sec-supertimeline")
    table = next(b for b in sec["blocks"] if b.get("t") == "table")
    assert 0 < len(table["rows"]) <= 5


def test_api(env):
    case = env["case"]
    ws, cid = os.path.dirname(case.path), case.id
    with TestClient(create_app(ws)) as cl:
        r = cl.post(f"/api/cases/{cid}/supertimeline/rebuild?wait=1")
        assert r.status_code == 200 and r.json()["result"]["total"] > 0
        s = cl.get(f"/api/cases/{cid}/supertimeline/summary").json()
        assert s["state"]["built"] and s["types"]
        r = cl.get(f"/api/cases/{cid}/supertimeline/events", params={"types": "fs.si", "page_size": 2})
        j = r.json()
        assert r.status_code == 200 and len(j["items"]) == 2 and j["next_cursor"]
        r2 = cl.get(f"/api/cases/{cid}/supertimeline/events", params={"types": "fs.si", "page_size": 2,
                                                                       "cursor": j["next_cursor"]})
        assert r2.json()["items"][0]["id"] != j["items"][0]["id"]
        assert cl.get(f"/api/cases/{cid}/supertimeline/events", params={"cursor": "bad"}).status_code == 400
        assert cl.get(f"/api/cases/{cid}/supertimeline/density", params={"bucket": "hour"}).status_code == 200
        assert cl.get(f"/api/cases/{cid}/supertimeline/density", params={"bucket": "week"}).status_code == 400
        r = cl.post(f"/api/cases/{cid}/supertimeline/export", json={"format": "csv"})
        assert r.status_code == 200 and r.json()["job_id"]
        assert cl.post(f"/api/cases/{cid}/supertimeline/export", json={"format": "pdf"}).status_code == 400


def test_scale_smoke(tmp_path):
    """150k events: build and a paged / pivot query stay fast (index on time)."""
    from analyser.core.case import Case
    case = Case.create(str(tmp_path), "Scale")
    ev = case.db.execute("INSERT INTO evidence(label, source_root, added_at) VALUES ('E', '/s', ?)", (T0,)).lastrowid
    it = _item(case, ev, "ev1:/log.db", "log.db", size=1, sha="00" * 32)
    case.db.executemany("INSERT INTO artifacts(item_id, type, category, ts, title, data) VALUES (?,?,?,?,?, '{}')",
                        [(it, "win.evtx.record", "Log", T0 + i * 7.0, f"r{i}") for i in range(150_000)])
    case.db.commit()
    t = time.monotonic()
    ST.build(case)
    case.db.commit()
    build_s = time.monotonic() - t
    t = time.monotonic()
    page = ST.events(case.db, ST.normalise_filters({"around": str(T0 + 500_000), "minutes": 5}), page_size=100)
    q_s = time.monotonic() - t
    assert len(page["items"]) == 86 and page["total"] == 86
    assert build_s < 60 and q_s < 2, (build_s, q_s)
    case.close()
