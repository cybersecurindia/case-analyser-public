"""Keyboard review shortcuts (favourite tags), tag statistics, review progress, report annex and Excel kind
'tags' - analyser/features/tag_stats.py."""
from __future__ import annotations

import io
import json
import os
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from analyser import edition
from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import tag_stats as TS
from analyser.features.report_render import build_model, normalise_settings, render
from analyser.features.report_render.model import SettingsError
from test_findings import demo_workspace

H = {"X-Examiner": "Examiner One"}
H2 = {"X-Examiner": "Examiner Two"}
GEN = 1767225600.0


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws, cid = demo_workspace(tmp_path_factory)
    path = os.path.join(ws, cid + ".case")
    db = sqlite3.connect(f"file:{os.path.join(path, 'case.db')}?mode=ro", uri=True, check_same_thread=False)
    with TestClient(create_app(ws)) as client:
        yield {"client": client, "c": cid, "db": db, "ws": ws, "path": path}
    db.close()


def api(env, method, path, expect=200, **kw):
    kw.setdefault("headers", H)
    r = env["client"].request(method, f"/api/cases/{env['c']}{path}", **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text[:800])
    return r.json()


def q(env, sql, *p):
    return env["db"].execute(sql, p).fetchall()


def _tag(env, name):
    return api(env, "POST", "/tags", json={"name": name})["id"]


@pytest.fixture(scope="module")
def tags(env):
    """Three tags; 'Relevant' on an e-mail with attachments (family) + two PDFs, 'Privileged' on one PDF."""
    rel, priv, none_ = _tag(env, "Relevant"), _tag(env, "Privileged"), _tag(env, "Not relevant")
    fam = q(env, "SELECT family_id, COUNT(*) n FROM items WHERE is_dir=0 AND family_id IS NOT NULL GROUP BY "
                 "family_id HAVING n > 1 ORDER BY family_id LIMIT 1")[0]
    pdfs = [r[0] for r in q(env, "SELECT id FROM items WHERE category='PDF' AND is_dir=0 AND COALESCE(family_id, id) "
                                 "<> ? AND (family_id IS NULL OR family_id = id) ORDER BY id LIMIT 2", fam[0])]
    assert len(pdfs) == 2
    api(env, "POST", "/tag-items", json={"tag_id": rel, "item_ids": [fam[0], *pdfs]})
    api(env, "POST", "/tag-items", headers=H2, json={"tag_id": priv, "item_ids": pdfs[:1]})
    return {"rel": rel, "priv": priv, "none": none_, "fam": fam[0], "fam_n": fam[1], "pdfs": pdfs}


# ---------------------------------------------------------------------------------------------- shortcuts
def test_shortcuts_per_user_and_audited(env, tags):
    s = api(env, "GET", "/tag-shortcuts")
    assert s["user"] == "Examiner One" and len(s["slots"]) == 9 and all(x["tag_id"] is None for x in s["slots"])
    out = api(env, "PUT", "/tag-shortcuts", json={"slots": [tags["rel"], None, tags["priv"]]})
    assert [x["tag_id"] for x in out["slots"][:3]] == [tags["rel"], None, tags["priv"]]
    assert out["slots"][0]["name"] == "Relevant" and out["slots"][0]["color"]
    # per user: the second examiner has their own strip
    assert all(x["tag_id"] is None for x in api(env, "GET", "/tag-shortcuts", headers=H2)["slots"])
    api(env, "PUT", "/tag-shortcuts", headers=H2, json={"slots": [tags["none"]]})
    assert api(env, "GET", "/tag-shortcuts")["slots"][0]["tag_id"] == tags["rel"]
    # validation
    api(env, "PUT", "/tag-shortcuts", json={"slots": list(range(10))}, expect=400)
    api(env, "PUT", "/tag-shortcuts", json={"slots": [999999]}, expect=404)
    api(env, "PUT", "/tag-shortcuts", json={"slots": ["x"]}, expect=400)
    api(env, "PUT", "/tag-shortcuts", json={}, expect=400)
    a = q(env, "SELECT actor, target, detail FROM audit WHERE action='tag.shortcuts' ORDER BY id")
    assert len(a) == 2 and a[0][0] == "Examiner One" and json.loads(a[0][2])["slots"] == {"1": "Relevant",
                                                                                         "3": "Privileged"}
    assert a[1][0] == "Examiner Two"


def test_deleted_tag_leaves_strip(env):
    t = _tag(env, "Temporary")
    api(env, "PUT", "/tag-shortcuts", headers={"X-Examiner": "Temp"}, json={"slots": [None, t]})
    api(env, "DELETE", f"/tags/{t}")
    assert api(env, "GET", "/tag-shortcuts", headers={"X-Examiner": "Temp"})["slots"][1]["tag_id"] is None


def test_shortcut_toggle_uses_audited_tag_routes(env, tags):
    """The UI toggles via /tag-items and /untag-items: both stay audited (tag.add / tag.remove)."""
    iid = q(env, "SELECT id FROM items WHERE category='Email' ORDER BY id DESC LIMIT 1")[0][0]
    n0 = q(env, "SELECT COUNT(*) FROM audit WHERE action IN ('tag.add','tag.remove')")[0][0]
    api(env, "POST", "/tag-items", json={"tag_id": tags["none"], "item_ids": [iid]})
    api(env, "POST", "/untag-items", json={"tag_id": tags["none"], "item_ids": [iid]})
    assert q(env, "SELECT COUNT(*) FROM audit WHERE action IN ('tag.add','tag.remove')")[0][0] == n0 + 2
    st = {t["id"]: t for t in api(env, "GET", "/tag-stats")["tags"]}
    assert st[tags["none"]]["items"] == 0 and st[tags["none"]]["last_action"] == "tag.remove"
    assert st[tags["none"]]["last_changed_by"] == "Examiner One"


# ---------------------------------------------------------------------------------------------- statistics
def test_tag_stats_counts(env, tags):
    st = api(env, "GET", "/tag-stats")
    by = {t["id"]: t for t in st["tags"]}
    rel = by[tags["rel"]]
    assert rel["items"] == 1 + len(tags["pdfs"])
    fam_ids = {r[0] for r in q(env, "SELECT id FROM items WHERE family_id=?", tags["fam"])}
    pdf_fam = {r[0] for r in q(env, f"SELECT id FROM items WHERE family_id IN ({','.join('?' * len(tags['pdfs']))})",
                               *tags["pdfs"])}
    assert rel["family_items"] == len(fam_ids | pdf_fam | set(tags["pdfs"]) | {tags["fam"]})
    assert rel["family_items"] >= rel["items"] + tags["fam_n"] - 1
    assert by[tags["priv"]]["items"] == 1 and by[tags["priv"]]["last_changed_by"] == "Examiner Two"
    assert rel["last_changed"].endswith("Z") and rel["last_action"] == "tag.add"
    assert st["tagged_items"] == len({tags["fam"], *tags["pdfs"]})
    assert [t["name"] for t in st["tags"]] == sorted((t["name"] for t in st["tags"]), key=str.lower)
    assert api(env, "GET", "/tag-stats") == st             # deterministic


def test_breakdown(env, tags):
    b = api(env, "GET", f"/tag-stats/breakdown?tag_ids={tags['rel']},{tags['priv']}")
    assert {t["id"] for t in b["tags"]} == {tags["rel"], tags["priv"]}
    assert sum(r["items"] for r in b["by_custodian"] if r["tag_id"] == tags["rel"]) == 3
    assert sum(r["items"] for r in b["by_evidence"] if r["tag_id"] == tags["rel"]) == 3
    assert all(r["evidence"] for r in b["by_evidence"])
    api(env, "GET", "/tag-stats/breakdown?tag_ids=x", expect=400)


def test_progress_documents_and_saved_search(env, tags):
    p = api(env, "GET", f"/tag-stats/progress?tag_ids={tags['rel']},{tags['priv']}")
    docs = q(env, "SELECT COUNT(*) FROM items WHERE is_dir=0 AND COALESCE(category,'') NOT IN "
                  "('Folder','Archive','Mail Store')")[0][0]
    assert p["total"] == docs and p["reviewed"] == 3 and p["remaining"] == docs - 3
    assert p["population"]["kind"] == "documents"
    assert sum(c["total"] for c in p["by_custodian"]) == docs
    assert sum(c["reviewed"] for c in p["by_custodian"]) == 3
    assert all(0 <= c["pct"] <= 100 for c in p["by_custodian"])
    # empty tag set: nothing reviewed
    assert api(env, "GET", "/tag-stats/progress")["reviewed"] == 0
    # saved search population (PDFs)
    ss = api(env, "POST", "/saved-searches", json={"name": "PDFs", "query": {"q": "", "filters": {"category": ["PDF"]}}})
    p2 = api(env, "GET", f"/tag-stats/progress?tag_ids={tags['rel']}&saved_search_id={ss['id']}")
    npdf = q(env, "SELECT COUNT(*) FROM items WHERE category='PDF' AND is_dir=0")[0][0]
    assert p2["population"]["name"] == "PDFs" and p2["total"] == npdf and p2["reviewed"] == len(tags["pdfs"])
    # ad-hoc search population
    sr = json.dumps({"q": "", "filters": {"category": ["PDF"]}})
    assert api(env, "GET", f"/tag-stats/progress?tag_ids={tags['rel']}&search={sr}")["total"] == npdf
    api(env, "GET", f"/tag-stats/progress?tag_ids={tags['rel']}&saved_search_id=99999", expect=404)
    api(env, "GET", "/tag-stats/progress?tag_ids=99999", expect=404)
    api(env, "GET", "/tag-stats/progress?search=notjson", expect=400)


# ---------------------------------------------------------------------------------------------- report / Excel
def test_report_annex(env, tags):
    with pytest.raises(SettingsError):
        normalise_settings({"include": {"tags": ["x"]}})
    assert normalise_settings({})["include"]["tags"] is False
    assert normalise_settings({"include": {"tags": [3, 1, 3]}})["include"]["tags"] == [1, 3]
    case = Case(env["path"], readonly=True)
    try:
        m = build_model(case, normalise_settings({"formats": ["html"]}), 1, GEN)
        assert not [s for s in m["sections"] if s["anchor"] == "sec-tags"]
        m = build_model(case, normalise_settings({"formats": ["html"], "include": {"tags": True}}), 1, GEN)
        sec = [s for s in m["sections"] if s["anchor"] == "sec-tags"]
        assert sec and sec[0]["title"] == "Tag summary" and sec[0]["appendix"]
        h = render(m, "html").decode()
        assert "Relevant" in h and "Tagged items per custodian" in h and "not evidence in themselves" in h
        sha = q(env, "SELECT sha256 FROM items WHERE id=?", tags["pdfs"][0])[0][0]
        if sha:
            assert sha in h
        m2 = build_model(case, normalise_settings({"formats": ["html"], "include": {"tags": [tags["priv"]]}}), 1, GEN)
        blocks = [s for s in m2["sections"] if s["anchor"] == "sec-tags"][0]["blocks"]
        tables = [b for b in blocks if b["t"] == "table"]
        assert [r[0] for r in tables[0]["rows"]] == ["Privileged"]
        assert len(tables[-1]["rows"]) == 1 and tables[-1]["rows"][0][1] == str(tags["pdfs"][0])
        assert render(m2, "html") == render(
            build_model(case, normalise_settings({"formats": ["html"], "include": {"tags": [tags["priv"]]}}), 1, GEN),
            "html")
    finally:
        case.close()


def test_xlsx_kind_tags(env, tags):
    from openpyxl import load_workbook
    r = env["client"].post(f"/api/cases/{env['c']}/xlsx", headers=H, json={"kind": "tags", "params": {}})
    assert r.status_code == 200, r.text
    jid = r.json()["job_id"]
    end = time.time() + 60
    while True:
        j = env["client"].get(f"/api/cases/{env['c']}/jobs/{jid}").json()
        if j["status"] in ("done", "failed"):
            break
        assert time.time() < end
        time.sleep(0.1)
    assert j["status"] == "done", j
    wb = load_workbook(os.path.join(env["path"], "exports", j["result"]["file"]))
    assert wb.sheetnames[:5] == ["Source & integrity", "Tag summary", "By custodian", "By evidence", "Tagged items"]
    rows = list(wb["Tagged items"].iter_rows(values_only=True))
    assert rows[0][:2] == ("Tag", "Item ID") and len(rows) - 1 == 3 + 1
    summ = {r[0]: r for r in list(wb["Tag summary"].iter_rows(values_only=True))[1:]}
    assert summ["Relevant"][1] == 3
    assert q(env, "SELECT COUNT(*) FROM audit WHERE action='export.xlsx' AND detail LIKE '%\"kind\": \"tags\"%'")[0][0]


# ---------------------------------------------------------------------------------------------- read-only / reader
def test_reader_edition_allows_shortcuts(env, monkeypatch):
    monkeypatch.setenv(edition.ENV_VAR, "reader")
    assert edition.READER_CAN_ANNOTATE
    r = env["client"].put(f"/api/cases/{env['c']}/tag-shortcuts", headers={"X-Examiner": "Reader"},
                          json={"slots": [None]})
    assert r.status_code == 200
    assert env["client"].get(f"/api/cases/{env['c']}/tag-stats", headers=H).status_code == 200


def test_report_section_without_tags(tmp_path):
    case = Case.create(str(tmp_path / "ws"), "Empty")
    try:
        blocks = TS.report_section(case.db, {"include": {"tags": True}})
        assert blocks[-1]["t"] == "note" and "No tags" in blocks[-1]["text"]
        assert TS.tag_stats(case.db) == {"tags": [], "tagged_items": 0, "tag_count": 0}
        assert TS.shortcuts(case.db, "")["slots"][0] == {"slot": 1, "tag_id": None, "name": None, "color": None}
    finally:
        case.close()


def test_zz_read_only_case_blocks_shortcut_writes_but_serves_stats(env, tmp_path):
    """Runs last: the read-only guard caches positives, so the module case stays read-only afterwards."""
    con = sqlite3.connect(os.path.join(env["path"], "case.db"))
    try:
        con.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES ('read_only', '1')")
        con.commit()
        r = env["client"].put(f"/api/cases/{env['c']}/tag-shortcuts", headers=H, json={"slots": []})
        assert r.status_code == 403 and "read-only" in r.json()["detail"]
        for p in ("/tag-shortcuts", "/tag-stats", "/tag-stats/breakdown", "/tag-stats/progress"):
            assert env["client"].get(f"/api/cases/{env['c']}{p}", headers=H).status_code == 200
    finally:
        con.execute("DELETE FROM case_info WHERE key='read_only'")
        con.commit()
        con.close()
