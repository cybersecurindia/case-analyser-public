"""Portable cases, read-only enforcement, self-contained check, editions (analyser/features/portable.py,
analyser/edition.py)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from analyser import edition
from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import portable
from test_findings import demo_workspace

H = {"X-Examiner": "Examiner QA"}


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws, cid = demo_workspace(tmp_path_factory)
    out = tmp_path_factory.mktemp("portable_out")
    os.environ.pop(edition.ENV_VAR, None)
    with TestClient(create_app(ws)) as client:
        e = {"client": client, "c": cid, "ws": ws, "out": str(out), "path": os.path.join(ws, cid + ".case")}
        _prepare(e)
        yield e


def api(env, method, path, expect=200, case=None, **kw):
    kw.setdefault("headers", H)
    r = env["client"].request(method, f"/api/cases/{case or env['c']}{path}", **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text[:800])
    return r.json() if r.headers.get("content-type", "").startswith("application/json") else r


def wait_job(env, job_id, case=None, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        j = api(env, "GET", f"/jobs/{job_id}", case=case)
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def src_db(env):
    con = sqlite3.connect(f"file:{env['path']}/case.db?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _prepare(env):
    """Two finding folders, findings on an attachment + an email, a tag, one examiner link to an outside item."""
    con = src_db(env)
    att = con.execute("SELECT i.id, i.parent_id, i.family_id FROM items i JOIN items p ON p.id = i.parent_id "
                      "WHERE i.stored=1 AND i.is_dir=0 AND p.category='Email' AND i.family_id = p.id LIMIT 1").fetchone()
    assert att, "demo data has an email attachment"
    other = con.execute("SELECT id FROM items WHERE stored=1 AND is_dir=0 AND parent_id IS NOT NULL AND family_id=id "
                        "AND category NOT IN ('Email') AND id NOT IN (SELECT id FROM items WHERE family_id=?) "
                        "ORDER BY id DESC LIMIT 1", (att["family_id"],)).fetchone()[0]
    lonely = con.execute("SELECT id FROM items WHERE stored=1 AND is_dir=0 AND family_id=id AND id<>? "
                         "AND thumb_sha256 IS NOT NULL ORDER BY id LIMIT 1", (other,)).fetchone()[0]
    con.close()
    fa = api(env, "POST", "/findings/folders", json={"name": "Portable A"})["id"]
    fb = api(env, "POST", "/findings/folders", json={"name": "Portable B"})["id"]
    f1 = api(env, "POST", "/findings", json={"target": {"kind": "item", "item_id": att["id"]}, "folder_id": fa,
                                             "title": "Attachment of interest"})["id"]
    f2 = api(env, "POST", "/findings", json={"target": {"kind": "item", "item_id": other}, "folder_id": fb,
                                             "title": "Other folder"})["id"]
    tag = api(env, "POST", "/tags", json={"name": "Disclose"})["id"]
    api(env, "POST", "/tag-items", json={"tag_id": tag, "item_ids": [lonely]})
    env.update(att=att["id"], att_parent=att["parent_id"], other=other, lonely=lonely, fa=fa, fb=fb, f1=f1, f2=f2,
               tag=tag)


def export(env, expect_status="done", **body):
    body.setdefault("dest_dir", env["out"])
    r = api(env, "POST", "/portable", json=body)
    j = wait_job(env, r["job_id"])
    assert j["status"] == expect_status, (j["message"], j)
    return j


def open_case(env, path):
    r = env["client"].post("/api/cases/open", json={"path": path}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------------------------------------- export
@pytest.fixture(scope="module")
def pc(env):
    """Portable case of finding folder A (family + linked), opened through the normal API."""
    j = export(env, scope="findings", folder_ids=[env["fa"]], name="Silver Harbour - prosecutor copy",
               note="For the prosecutor.\nFolder A only.", include_reports=False)
    res = j["result"]
    summary = open_case(env, res["path"])
    return {"job": j, "res": res, "path": res["path"], "id": summary["id"], "summary": summary}


def test_validation(env):
    api(env, "POST", "/portable", expect=400, json={"scope": "nope", "name": "x", "dest_dir": env["out"]})
    api(env, "POST", "/portable", expect=400, json={"scope": "all", "dest_dir": env["out"]})
    api(env, "POST", "/portable", expect=400, json={"scope": "all", "name": "x", "dest_dir": env["out"] + "/missing"})
    api(env, "POST", "/portable", expect=400, json={"scope": "all", "name": "x", "dest_dir": env["path"]})
    api(env, "POST", "/portable", expect=400, json={"scope": "search", "name": "x", "dest_dir": env["out"]})
    api(env, "POST", "/portable", expect=404, json={"scope": "tags", "tag_ids": [99999], "name": "x",
                                                    "dest_dir": env["out"]})
    api(env, "POST", "/portable", expect=400, json={"scope": "search", "search": {"q": "zzzqqqnotthere"},
                                                    "name": "x", "dest_dir": env["out"]})
    p = api(env, "POST", "/portable/preview", json={"scope": "findings", "folder_ids": [env["fa"]]})
    assert p["items"] >= 2 and p["findings"] == 1 and p["structural_items"] >= 1 and p["bytes"] > 0


def test_portable_folder_layout_and_manifest(env, pc):
    path, res = pc["path"], pc["res"]
    assert path.endswith(".case") and os.path.isdir(path) and not os.path.exists(path + ".partial")
    assert sorted(os.listdir(path)) >= ["PORTABLE_MANIFEST.json", "README.txt", "case.db"]
    for f in ("store", "exports", "manifest.json"):
        assert os.path.exists(os.path.join(path, f))
    m = json.load(open(os.path.join(path, "PORTABLE_MANIFEST.json"), encoding="utf-8"))
    assert hashlib.sha256(open(os.path.join(path, "PORTABLE_MANIFEST.json"), "rb").read()).hexdigest() \
        == res["manifest_sha256"]
    assert m["format"] == portable.FORMAT and m["read_only"] is True and m["tool_version"]
    assert m["source"]["case_id"] == env["c"] and m["source"]["name"] == "Operation Silver Harbour"
    assert len(m["source"]["evidence"]) == 4 and all(e["manifest_sha256"] for e in m["source"]["evidence"])
    assert m["source"]["manifest_sha256"] == hashlib.sha256(
        open(os.path.join(env["path"], "manifest.json"), "rb").read()).hexdigest()
    assert m["counts"]["items"] == res["counts"]["items"] > 0
    assert m["packs"], "pack files listed"
    for p in m["packs"]:
        b = open(os.path.join(path, *p["file"].split("/")), "rb").read()
        assert len(b) == p["bytes"] and hashlib.sha256(b).hexdigest() == p["sha256"]
    readme = open(os.path.join(path, "README.txt"), encoding="utf-8").read()
    assert "free MIRA Examine" in readme and "For the prosecutor." in readme and "read-only" in readme
    # the job result and the source audit carry the manifest hash
    a = api(env, "GET", "/audit?action=portable.export")["items"][0]
    assert a["detail"]["manifest_sha256"] == res["manifest_sha256"] and a["actor"] == "Examiner QA"


def test_portable_contents(env, pc):
    con = sqlite3.connect(os.path.join(pc["path"], "case.db"))
    con.row_factory = sqlite3.Row
    src = src_db(env)
    info = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
    assert info["read_only"] == "1" and info["portable_of"] == "Operation Silver Harbour"
    assert info["portable_of_id"] == env["c"] and info["portable_created_by"] == "Examiner QA"
    assert float(info["portable_created_at"]) > 0 and info["name"] == "Silver Harbour - prosecutor copy"
    ids = {r[0] for r in con.execute("SELECT id FROM items")}
    structural = {r[0] for r in con.execute("SELECT item_id FROM portable_structural")}
    full = ids - structural
    # selected item, its family (the parent email) and ancestors; unrelated material stays out
    assert env["att"] in full and env["att_parent"] in full
    assert env["other"] not in ids and env["lonely"] not in ids
    assert len(ids) < src.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    # every item keeps id, vpath and hashes; the tree is connected up to an evidence root
    for r in con.execute("SELECT * FROM items"):
        s = src.execute("SELECT * FROM items WHERE id=?", (r["id"],)).fetchone()
        for k in ("vpath", "name", "sha256", "md5", "sha1", "size", "parent_id", "family_id", "evidence_id", "category"):
            assert r[k] == s[k], (r["id"], k)
        assert r["parent_id"] is None or r["parent_id"] in ids
        if r["id"] in structural:
            assert r["stored"] == 0 and r["thumb_sha256"] is None
        else:
            assert r["stored"] == s["stored"]
    assert structural and con.execute("PRAGMA foreign_key_check").fetchall() == []
    assert con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    # no data of items outside the selection
    for t in ("emails", "artifacts", "entity_hits", "keyword_hits", "item_tags", "hash_hits", "comms"):
        bad = [r[0] for r in con.execute(f"SELECT item_id FROM {t} WHERE item_id IS NOT NULL") if r[0] not in full]
        assert not bad, (t, bad[:5])
    assert {r[0] for r in con.execute("SELECT rowid FROM fts_items")} == \
        {r[0] for r in src.execute("SELECT rowid FROM fts_items")} & ids
    assert full <= {r[0] for r in con.execute("SELECT rowid FROM fts_items")} | \
        {r[0] for r in con.execute("SELECT id FROM items WHERE is_dir=1")}
    assert con.execute("SELECT COUNT(*) FROM fts_items WHERE rowid IN (SELECT item_id FROM portable_structural) "
                       "AND content <> ''").fetchone()[0] == 0
    n_ent = con.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    assert 0 < n_ent < src.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    # findings: only folder A; links only to items that travel
    assert [r[0] for r in con.execute("SELECT id FROM findings")] == [env["f1"]]
    assert [r[0] for r in con.execute("SELECT name FROM finding_folders")] == ["Portable A"]
    assert all(r[0] in full for r in con.execute("SELECT item_id FROM finding_links WHERE item_id IS NOT NULL"))
    assert con.execute("SELECT COUNT(*) FROM finding_links").fetchone()[0] > 0
    assert con.execute("SELECT COUNT(*) FROM evidence").fetchone()[0] == 4
    assert con.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0
    # audit: case history + this export, nothing about other findings
    acts = [r[0] for r in con.execute("SELECT action FROM audit ORDER BY id")]
    assert "case.create" in acts and "ingest.done" in acts and acts[-1] == "portable.create"
    assert con.execute("SELECT COUNT(*) FROM audit WHERE target=?", (f"finding:{env['f2']}",)).fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM audit WHERE target=?", (f"finding:{env['f1']}",)).fetchone()[0] >= 1
    # blobs: exactly natives + thumbnails of complete items, byte-identical chunks, verified
    want = {r[0] for r in con.execute("SELECT sha256 FROM items WHERE stored=1")} \
        | {r[0] for r in con.execute("SELECT thumb_sha256 FROM items WHERE thumb_sha256 IS NOT NULL")}
    have = {r[0]: r[1] for r in con.execute("SELECT sha256, chunks FROM blobs")}
    assert set(have) == want
    for sha, chunks in have.items():
        assert src.execute("SELECT chunks FROM blobs WHERE sha256=?", (sha,)).fetchone()[0] == chunks
    con.close()
    src.close()
    c = Case(pc["path"], readonly=True)
    try:
        for sha in have:
            assert c.cas.verify(sha)
    finally:
        c.close()
    assert sum(os.path.getsize(os.path.join(pc["path"], "store", f)) for f in os.listdir(os.path.join(pc["path"], "store"))) \
        < sum(os.path.getsize(os.path.join(env["path"], "store", f)) for f in os.listdir(os.path.join(env["path"], "store")))


def test_portable_opens_with_normal_api(env, pc):
    cid, s = pc["id"], pc["summary"]
    assert s["read_only"] is True and s["portable_of"] == "Operation Silver Harbour" and s["self_contained"] is True
    assert s["name"] == "Silver Harbour - prosecutor copy" and s["items"] >= pc["res"]["counts"]["files"] > 0
    got = api(env, "GET", "", case=cid)
    assert got["read_only"] is True and len(got["evidence"]) == 4
    listed = [c for c in env["client"].get("/api/cases", headers=H).json() if c["id"] == cid]
    assert listed and listed[0]["read_only"] is True
    r = api(env, "POST", "/search", case=cid, json={"q": "", "page_size": 500})
    hits = {h["id"] for h in r["items"]}
    assert env["att"] in hits and env["other"] not in hits
    item = api(env, "GET", f"/items/{env['att']}", case=cid)
    src_item = api(env, "GET", f"/items/{env['att']}")
    assert item["sha256"] == src_item["sha256"] and item["vpath"] == src_item["vpath"]
    raw = env["client"].get(f"/api/cases/{cid}/items/{env["att"]}/content", headers=H)
    assert raw.status_code == 200 and hashlib.sha256(raw.content).hexdigest() == item["sha256"]
    assert api(env, "GET", f"/items/{env['other']}", case=cid, expect=404)
    f = api(env, "GET", "/findings", case=cid)
    fl = f["items"] if isinstance(f, dict) else f
    assert [x["id"] for x in fl] == [env["f1"]]
    one = api(env, "GET", f"/findings/{env['f1']}", case=cid)
    assert one["title"] == "Attachment of interest" and one["item_id"] == env["att"]
    assert api(env, "GET", "/reports", case=cid)["total"] == 0
    assert api(env, "GET", "/tree", case=cid)
    assert api(env, "GET", "/overview", case=cid)


def test_selfcheck_and_verify_on_portable(env, pc):
    sc = api(env, "GET", "/selfcheck", case=pc["id"])
    assert sc["ok"] and sc["self_contained"] and sc["read_only"] and sc["portable_manifest"]
    assert sc["blobs"]["missing"] == 0 and sc["missing_packs"] == [] and sc["items"]["structural"] >= 1
    assert sc["items"]["stored"] > 0
    assert sc["items"]["files"] - sc["items"]["structural_files"] == sc["items"]["stored"] + sc["items"]["not_stored"]
    assert os.path.basename(pc["path"]) == "Silver-Harbour-prosecutor-copy.case"
    j = wait_job(env, api(env, "POST", "/selfcheck/verify", case=pc["id"])["job_id"], case=pc["id"])
    assert j["status"] == "done" and j["result"]["passed"] is True, j
    assert j["result"]["manifest"]["ok"] and j["result"]["manifest"]["manifest_sha256"] == pc["res"]["manifest_sha256"]
    assert j["result"]["checked"] == j["result"]["ok"] == sc["blobs"]["count"]


def test_tampering_is_detected(env):
    j = export(env, scope="tags", tag_ids=[env["tag"]], name="Tamper test")
    path = j["result"]["path"]
    cid = open_case(env, path)["id"]
    con = sqlite3.connect(os.path.join(path, "case.db"))
    assert env["lonely"] in {r[0] for r in con.execute("SELECT id FROM items WHERE stored=1")}
    assert [r[0] for r in con.execute("SELECT name FROM tags")] == ["Disclose"]
    con.close()
    pack = os.path.join(path, "store", "pack-00001.dat")
    b = bytearray(open(pack, "rb").read())
    b[len(b) // 2] ^= 0xFF
    open(pack, "wb").write(bytes(b))
    j = wait_job(env, api(env, "POST", "/selfcheck/verify", case=cid)["job_id"], case=cid)
    assert j["status"] == "done" and j["result"]["passed"] is False
    assert j["result"]["manifest"]["packs_failed"] == ["store/pack-00001.dat"] and j["result"]["failed_count"] >= 1
    assert "FAILED" in j["message"]


def test_scope_all_search_and_reports(env):
    # a generated report in the source travels when asked
    rep = api(env, "POST", "/reports", json={"title": "Portable test report", "formats": ["html"]})
    wait_job(env, rep["job_id"])
    j = export(env, scope="all", name="Everything", include_reports=True)
    path = j["result"]["path"]
    con, src = sqlite3.connect(os.path.join(path, "case.db")), src_db(env)
    for t in ("items", "emails", "artifacts", "entities", "entity_hits", "findings", "finding_links", "tags",
              "item_tags", "blobs", "comms", "keyword_hits", "hash_hits", "automation_rules", "reports"):
        assert con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] == \
            src.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0], t
    assert con.execute("SELECT COUNT(*) FROM portable_structural").fetchone()[0] == 0
    assert portable.items_digest(con) == portable.items_digest(src) == j["result"]["items_digest"]
    con.close()
    src.close()
    cid = open_case(env, path)["id"]
    reps = api(env, "GET", "/reports", case=cid)
    assert reps["total"] >= 1 and reps["items"][0]["status"] == "ready"
    r = env["client"].get(reps["items"][0]["files"][0]["url"], headers=H)
    assert r.status_code == 200 and b"Portable test report" in r.content
    # search scope without family: the attachment travels, its parent e-mail is structural only
    name = api(env, "GET", f"/items/{env['att']}")["name"]
    j = export(env, scope="search", search={"q": f'name:"{name}"'}, include_family=False, include_linked=False,
               name="Search only")
    con = sqlite3.connect(os.path.join(j["result"]["path"], "case.db"))
    assert env["att"] in {r[0] for r in con.execute("SELECT id FROM items WHERE stored=1")}
    assert env["att_parent"] in {r[0] for r in con.execute("SELECT item_id FROM portable_structural")}
    assert con.execute("SELECT COUNT(*) FROM emails WHERE item_id=?", (env["att_parent"],)).fetchone()[0] == 0
    # the finding on the attachment travels; links to outside items are dropped and counted
    assert [r[0] for r in con.execute("SELECT id FROM findings")] == [env["f1"]]
    info = dict(con.execute("SELECT key, value FROM case_info").fetchall())
    dropped = j["result"]["counts"]["dropped_links"]
    assert dropped > 0 and info["portable_dropped_links"] == str(dropped)
    assert any("linked-data" in n for n in j["result"]["notes"])
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
    con.close()
    # same name again -> conflict
    api(env, "POST", "/portable", expect=409, json={"scope": "all", "name": "Everything", "dest_dir": env["out"]})


# ------------------------------------------------------------------------------------------- read-only
def _fill(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


def _non_get_routes(app):
    for path, ops in app.openapi()["paths"].items():
        for method in ops:
            if method.lower() not in ("get", "head", "options"):
                yield method.upper(), path


def test_read_only_blocks_every_mutating_route(env, pc):
    """Walk the REAL router: on a read-only case every non-GET case route is refused with 403 unless allow-listed."""
    app = env["client"].app
    before = hashlib.sha256(b"".join(
        repr(r).encode() for t in ("items", "findings", "finding_links", "finding_folders", "tags", "item_tags",
                                   "keyword_lists", "saved_searches", "reports", "case_info", "evidence",
                                   "automation_rules")
        for r in sqlite3.connect(os.path.join(pc["path"], "case.db")).execute(f"SELECT * FROM {t} ORDER BY 1"))).hexdigest()
    allowed_seen, blocked = set(), 0
    routes = sorted(set(_non_get_routes(app)))
    assert len(routes) > 30
    for method, path in routes:
        if not path.startswith("/api/cases/{c}/"):
            continue
        rest = _fill(path[len("/api/cases/{c}"):])
        if edition._ALLOWED_RE.match(rest):
            allowed_seen.add(path[len("/api/cases/{c}"):])
            continue
        r = env["client"].request(method, f"/api/cases/{pc['id']}{rest}", json={}, headers=H)
        assert r.status_code == 403, (method, path, r.status_code, r.text[:200])
        assert "read-only" in r.json()["detail"]
        blocked += 1
    assert blocked >= 25
    # every allow-list entry is a real route and is a known read-type request (reviewed list)
    assert allowed_seen == {"/search", "/reports/search-terms", "/reports/search-terms.csv",
                            "/reports/search-terms.html", "/report", "/report/save", "/items/{iid}/save", "/export",
                            "/verify", "/selfcheck/verify", "/jobs/{job_id}/cancel", "/portable", "/portable/preview",
                            "/signing/verify", "/persons/{pid}/export", "/colocation/export",
                            "/key-evidence/export", "/app-finder/candidates/{cand_id}/preview",
                            "/data-export/plan", "/data-export/start", "/data-export/jobs/{job_id}/cancel",
                            "/data-export/jobs/{job_id}/resume",
                            "/supertimeline/export",   # writes a CSV / Excel file under exports/ (audited)
                            "/exhibit/export"}         # technical details document under exports/ (audited)
    # explicit spot checks of the important mutations
    for method, p, body in (("POST", "/tags", {"name": "x"}), ("POST", "/tag-items", {"tag_id": 1, "item_ids": [1]}),
                            ("POST", "/findings", {"target": {"kind": "item", "item_id": env["att"]}}),
                            ("DELETE", f"/findings/{env['f1']}", None), ("POST", "/evidence", {"path": "/tmp"}),
                            ("PUT", "/process/info", {"agency": "x"}), ("POST", "/reports", {"title": "x"}),
                            ("POST", "/keyword-lists", {"name": "x", "terms": "a"}),
                            ("PATCH", "/anything-new", {}), ("POST", "/future/mutating/endpoint", {})):
        api(env, method, p, expect=403, case=pc["id"], json=body)
    after = hashlib.sha256(b"".join(
        repr(r).encode() for t in ("items", "findings", "finding_links", "finding_folders", "tags", "item_tags",
                                   "keyword_lists", "saved_searches", "reports", "case_info", "evidence",
                                   "automation_rules")
        for r in sqlite3.connect(os.path.join(pc["path"], "case.db")).execute(f"SELECT * FROM {t} ORDER BY 1"))).hexdigest()
    assert before == after
    # reads still work, and the source case is unaffected
    api(env, "POST", "/search", case=pc["id"], json={"q": ""})
    api(env, "GET", "/tags", case=pc["id"])
    t = api(env, "POST", "/tags", json={"name": "Still writable"})
    assert t["name"] == "Still writable"
    assert api(env, "GET", "")["read_only"] is False


def test_self_contained_flag(env, tmp_path):
    sc = api(env, "GET", "/selfcheck")
    assert sc["self_contained"] is True and sc["ok"] is True and sc["blobs"]["missing"] == 0
    assert sc["items"]["files"] == sc["items"]["stored"] + sc["items"]["not_stored"]
    assert all(e["store_natives"] for e in sc["evidence"]) and sc["read_only"] is False
    j = wait_job(env, api(env, "POST", "/selfcheck/verify")["job_id"])
    assert j["result"]["passed"] is True and j["result"]["manifest"] is None and j["kind"] == "verify"
    assert api(env, "GET", "/selfcheck")["last_verify"]["job_id"] == j["id"]
    # index-only evidence (advanced option) marks the case NOT self-contained
    c = Case.create(str(tmp_path / "ws2"), "Index only")
    assert edition.case_flags(c.db) == {"read_only": False, "portable_of": None, "self_contained": True}
    c.db.execute("INSERT INTO evidence(label, source_root, added_at, options) VALUES ('e', '/gone', 1, ?)",
                 (json.dumps({"store_natives": False}),))
    c.db.commit()
    assert edition.case_flags(c.db)["self_contained"] is False
    cid = open_case(env, c.path)
    assert cid["self_contained"] is False
    sc = api(env, "GET", "/selfcheck", case=cid["id"])
    assert sc["ok"] is False and "NOT self-contained" in sc["verdict"] and sc["evidence"][0]["source_available"] is False
    c.close()


def test_add_evidence_index_only_records_flag(env, tmp_path, monkeypatch):
    from analyser.api.routes import cases as cases_mod
    monkeypatch.setattr(cases_mod, "spawn_ingest", lambda *_a, **_k: 0)
    c = Case.create(str(tmp_path / "ws3"), "Flag")
    cid = open_case(env, c.path)["id"]
    src = tmp_path / "ev"
    src.mkdir()
    (src / "a.txt").write_text("x")
    api(env, "POST", "/evidence", case=cid, json={"path": str(src), "options": {"store_natives": False}})
    assert c.info()["self_contained"] == "0"
    assert api(env, "GET", "", case=cid)["self_contained"] is False
    # licence hook guards ingest
    monkeypatch.setattr(cases_mod, "licence_ok", lambda: False)
    r = api(env, "POST", "/evidence", case=cid, expect=403, json={"path": str(src)})
    assert "not licensed" in r["detail"]
    c.close()


# -------------------------------------------------------------------------------------------- editions
def test_edition_detection(monkeypatch, tmp_path):
    monkeypatch.delenv(edition.ENV_VAR, raising=False)
    monkeypatch.setattr(edition, "_marker_dirs", lambda: [str(tmp_path)])
    assert edition.edition() == "full" and edition.licence_ok() is True
    (tmp_path / "edition.txt").write_text(" Reader\n")
    assert edition.edition() == "reader" and edition.is_reader()
    monkeypatch.setenv(edition.ENV_VAR, "full")
    assert edition.edition() == "full"
    monkeypatch.setenv(edition.ENV_VAR, "nonsense")
    assert edition.edition() == "reader"
    (tmp_path / "edition.txt").write_text("garbage")
    assert edition.edition() == "full"
    info = edition.edition_info()
    assert info["edition"] == "full" and info["can_process"] and info["can_create_case"]


def test_reader_edition_api(env, pc, monkeypatch, tmp_path):
    assert env["client"].get("/api/system", headers=H).json()["edition"] == "full"
    monkeypatch.setenv(edition.ENV_VAR, "reader")
    s = env["client"].get("/api/system", headers=H).json()
    assert s["edition"] == "reader" and s["edition_info"]["can_process"] is False
    assert s["edition_info"]["can_annotate"] is True
    cl = env["client"]
    for method, path, body in (("POST", "/api/cases", {"name": "New"}),
                               ("POST", f"/api/cases/{env['c']}/evidence", {"path": str(tmp_path)}),
                               ("POST", "/api/process/scan", {"path": str(tmp_path)}),
                               ("POST", "/api/process/check-folder", {"path": str(tmp_path / "n"), "create": True}),
                               ("PUT", f"/api/cases/{env['c']}/process/info", {"agency": "x"}),
                               ("POST", f"/api/cases/{env['c']}/automation/run", {}),
                               ("POST", f"/api/cases/{env['c']}/hashsets/match", {}),
                               ("POST", "/api/hashsets/import", {})):
        r = cl.request(method, path, json=body, headers=H)
        assert r.status_code == 403 and "reader edition" in r.json()["detail"], (path, r.status_code, r.text[:200])
    assert not (tmp_path / "n").exists()
    # opening cases, searching and (by default) annotating a normal case stay available
    assert cl.post("/api/cases/open", json={"path": env["path"]}, headers=H).status_code == 200
    api(env, "POST", "/search", json={"q": ""})
    assert api(env, "POST", "/tags", json={"name": "Reader note"})["name"] == "Reader note"
    api(env, "POST", "/tags", case=pc["id"], expect=403, json={"name": "x"})      # portable stays read-only
    # single switch: strict reader
    monkeypatch.setattr(edition, "READER_CAN_ANNOTATE", False)
    r = api(env, "POST", "/tags", expect=403, json={"name": "Nope"})
    assert "read-only" in r["detail"]
    api(env, "POST", "/search", json={"q": ""})
    monkeypatch.setattr(edition, "READER_CAN_EXPORT_PORTABLE", False)
    api(env, "POST", "/portable/preview", expect=403, json={"scope": "all"})


def test_reader_edition_desktop(monkeypatch):
    from analyser.desktop import processor
    from analyser.desktop.bridge import Bridge
    monkeypatch.delenv(edition.ENV_VAR, raising=False)
    monkeypatch.setattr(edition, "_marker_dirs", lambda: [])
    assert processor.blocked_reason() is None
    monkeypatch.setattr(edition, "licence_ok", lambda: False)
    assert processor.blocked_reason() == edition.LICENCE_MESSAGE
    monkeypatch.setattr(edition, "licence_ok", lambda: True)
    monkeypatch.setenv(edition.ENV_VAR, "reader")
    assert "reader edition" in processor.blocked_reason()
    shown = []
    import analyser.desktop.shell as shell
    monkeypatch.setattr(shell, "message_box", lambda t, m: shown.append((t, m)))
    monkeypatch.setattr(shell, "main", lambda *a, **k: pytest.fail("Processor must not start in the reader edition"))
    assert processor.main([]) == 2 and shown and shown[0][0] == "Arcanix MIRA Process"

    class FakeShell:
        kind, data_dir, initial_case = "examiner", "/tmp", None
        opened = []

        def open_app(self, kind, path):
            self.opened.append(kind)

    br = Bridge(FakeShell())
    assert br.open_processor() is False and FakeShell.opened == []
    assert br.app_info()["edition"] == "reader"
    br.open_examiner(None)
    assert FakeShell.opened == ["examiner"]
    monkeypatch.setenv(edition.ENV_VAR, "full")
    assert br.open_processor() is True and FakeShell.opened == ["examiner", "processor"]
