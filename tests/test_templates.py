"""Case templates (analyser/features/templates.py): bundled library validity, Indic term conversion, preview / apply /
re-apply / remove with audit, rule resolution and run, checklist, user library import / copy / export / delete,
reader-edition and read-only guards, per-case hit test."""
from __future__ import annotations

import json
import os
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.core.categories import CATEGORIES, ENTITY_TYPES
from analyser.extract.keywords import Matcher
from analyser.features import templates as TP
from analyser.features import templates_store as S

HDR = {"X-Examiner": "Examiner One"}
T0 = 1710000000.0
EXPECTED = {"cyber-financial-fraud", "ndps-narcotics", "pocso-csam", "cheating-forgery", "murder-missing-person",
            "corruption-da", "terror-uapa", "gambling-betting", "cyber-stalking-harassment", "data-theft-insider"}


def build_case(ws) -> Case:
    case = Case.create(str(ws), "Tpl Case", "", "QA")
    db = case.db
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status, manifest_sha256) "
               "VALUES (1, 'Phone', '/src', ?, 'done', ?)", (T0, "ab" * 32))
    texts = {1: "bhai otp bata do jaldi, account band ho jayega",
             2: "Your OTP is 482913. Never share your OTP with anyone. -Bank",
             3: "UTR 412345678901 received Rs 5000",
             4: "kal dinner pe milte hain, mummy ne bulaya hai",
             5: "वह मालिक है और माल नहीं है"}
    for iid, text in texts.items():
        db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, size, category) VALUES (?,1,?,?,'txt',?,'Text')",
                   (iid, f"ev1:/m{iid}.txt", f"m{iid}.txt", len(text)))
        db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,'')", (iid, f"m{iid}.txt", text))
    db.commit()
    return case


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "appdata"))
    monkeypatch.delenv("CASE_ANALYSER_EDITION", raising=False)
    case = build_case(tmp_path / "ws")
    cid, path = case.id, case.path
    case.close()
    with TestClient(create_app(str(tmp_path / "ws"))) as client:
        yield {"client": client, "c": cid, "path": path}


def db_of(env):
    con = sqlite3.connect(os.path.join(env["path"], "case.db"))
    con.row_factory = sqlite3.Row
    return con


def wait_jobs(env, timeout=30):
    t = time.time() + timeout
    while time.time() < t:
        con = db_of(env)
        busy = con.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
        con.close()
        if not busy:
            time.sleep(0.2)
            con = db_of(env)
            busy = con.execute("SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')").fetchone()[0]
            con.close()
            if not busy:
                return
        time.sleep(0.1)
    raise AssertionError("jobs did not finish")


# ------------------------------------------------------------------------------------------------ library
def test_bundled_library_is_valid_and_complete():
    b = S.bundled()
    assert EXPECTED <= set(b)
    for t in b.values():
        assert t["status"] == "starter" and "review locally" in t["review_note"]
        assert t["packs"] and t["checklist"] and t["report_sections"] and t["rules"]
        assert set(t["entity_types"]) <= set(ENTITY_TYPES)
        assert set(t["artifact_categories"]) <= set(CATEGORIES) | {"Financial"}
        # every term compiles into the matcher used by keyword lists
        rows = [{"id": i, **S.list_term(x)} for i, x in enumerate((x for p in t["packs"] for x in p["terms"]), 1)]
        m = Matcher(rows)
        assert not m.errors, (t["id"], m.errors)
        # finding folders named by rules are report sections (one report outline)
        secs = {s["name"] for s in t["report_sections"]}
        for r in t["rules"]:
            if r["action"]["type"] == "finding_folder":
                assert r["action"]["folder_name"] in secs, (t["id"], r["name"])
    assert b["pocso-csam"]["sensitive"] and b["pocso-csam"]["hash_sets"]["required"]
    assert b["terror-uapa"]["sensitive"]


def test_canonical_hash_is_stable():
    t = S.bundled()["ndps-narcotics"]
    assert S.sha256_of(t) == S.sha256_of(json.loads(json.dumps(t)))
    assert S.sha256_of(t) != S.sha256_of(dict(t, version="9.9.9"))


def test_indic_literal_gets_script_aware_boundaries():
    row = S.list_term("माल")
    assert row["is_regex"]
    m = Matcher([{"id": 1, **row}])
    assert m.scan("यह माल है")
    assert not m.scan("वह मालिक है")
    assert S.list_term("ganja") == {"term": "ganja", "is_regex": False, "case_sensitive": False}
    assert S.list_term("/\\d{12}/")["is_regex"]
    assert S.list_term("case:ABC") == {"term": "ABC", "is_regex": False, "case_sensitive": True}
    pre = Matcher([{"id": 1, **S.list_term("चरस*")}])
    assert pre.scan("चरसी")


@pytest.mark.parametrize("bad,msg", [
    ({}, "id"),
    ({"id": "X Y", "name": "n", "version": "1.0"}, "id must"),
    ({"id": "ok-id", "name": "n", "version": "one"}, "version"),
    ({"id": "ok-id", "name": "n", "version": "1.0", "packs": [{"id": "p1", "name": "P", "terms": ["/(/"]}]}, "regular"),
    ({"id": "ok-id", "name": "n", "version": "1.0", "entity_types": ["nope"], "checklist": [{"id": "a", "question": "q"}]}, "entity"),
    ({"id": "ok-id", "name": "n", "version": "1.0", "processing": {"rm_rf": True}}, "processing"),
    ({"id": "ok-id", "name": "n", "version": "1.0", "packs": [{"id": "p1", "name": "P", "terms": ["x"]}],
      "rules": [{"name": "r", "condition": {"type": "keyword_pack", "packs": ["nope"]}, "action": {"type": "tag", "tag_name": "t"}}]}, "unknown keyword pack"),
    ({"id": "ok-id", "name": "n", "version": "1.0"}, "empty"),
])
def test_validation_rejects(bad, msg):
    with pytest.raises(S.TemplateError) as e:
        S.validate(bad)
    assert msg.lower() in str(e.value).lower()


# ------------------------------------------------------------------------------------------------ apply / remove
def test_preview_apply_reapply_remove(env):
    cl, c = env["client"], env["c"]
    lib = cl.get("/api/templates").json()["items"]
    assert EXPECTED <= {x["id"] for x in lib}
    pv = cl.post(f"/api/cases/{c}/templates/preview", json={"template_id": "cyber-financial-fraud"}).json()
    assert pv["keyword_lists"] and all(x["action"] == "create" for x in pv["keyword_lists"])
    assert pv["checklist"]["add"] == 10 and pv["case_items"] == 5
    con = db_of(env)
    assert con.execute("SELECT COUNT(*) FROM keyword_lists").fetchone()[0] == 0       # preview wrote nothing
    con.close()

    r = cl.post(f"/api/cases/{c}/templates/apply", json={"template_id": "cyber-financial-fraud"}, headers=HDR)
    assert r.status_code == 200, r.text
    app = r.json()
    ch = app["changes"]
    t = S.bundled()["cyber-financial-fraud"]
    assert len(ch["keyword_lists"]) == len(t["packs"]) + len(t["patterns"])
    assert all(x["created"] for x in ch["keyword_lists"] + ch["rules"] + ch["folders"])
    assert len(ch["rules"]) == len(t["rules"]) and not ch["skipped"]
    assert ch["checklist"]["added"] == len(t["checklist"])
    assert ch["processing_recommended"]["ocr_images"] is True
    assert app["run_started"] is True
    wait_jobs(env)

    con = db_of(env)
    a = con.execute("SELECT * FROM audit WHERE action='template.apply'").fetchone()
    d = json.loads(a["detail"])
    assert a["actor"] == "Examiner One" and d["sha256"] == S.sha256_of(t) and d["version"] == t["version"]
    row = con.execute("SELECT * FROM tpl_applications").fetchone()
    assert json.loads(row["template_json"]) == t
    # rules ran after the keyword scan: the scam message is tagged, the bank OTP warning is not
    tagged = {r[0] for r in con.execute("SELECT it.item_id FROM item_tags it JOIN tags t ON t.id=it.tag_id "
                                        "WHERE t.name='Fraud: priority review'")}
    assert tagged == {1}
    utr = {r[0] for r in con.execute("SELECT it.item_id FROM item_tags it JOIN tags t ON t.id=it.tag_id "
                                     "WHERE t.name='Transaction references'")}
    assert utr == {3}
    folders = {r[0] for r in con.execute("SELECT name FROM finding_folders")}
    assert {s["name"] for s in t["report_sections"]} <= folders
    con.close()

    # re-apply: everything reused, nothing duplicated
    app2 = cl.post(f"/api/cases/{c}/templates/apply", json={"template_id": "cyber-financial-fraud"}, headers=HDR).json()
    ch2 = app2["changes"]
    assert not any(x["created"] for x in ch2["keyword_lists"] + ch2["rules"] + ch2["folders"])
    assert ch2["checklist"]["added"] == 0
    assert app2["run_started"] is False

    # remove the second application: it created nothing, so nothing is deleted
    rm2 = cl.post(f"/api/cases/{c}/templates/applications/{app2['id']}/remove", headers=HDR).json()
    assert rm2["removal"]["keyword_lists"] == [] and rm2["removed_by"] == "Examiner One"

    # answer one checklist question, bookmark into one folder, then remove the first application
    lst = cl.get(f"/api/cases/{c}/templates").json()
    q0 = lst["checklist"][0]
    r = cl.put(f"/api/cases/{c}/templates/checklist/{q0['id']}", json={"status": "answered", "answer": "UTR found in m3"},
               headers=HDR)
    assert r.status_code == 200 and r.json()["status"] == "answered"
    assert cl.put(f"/api/cases/{c}/templates/checklist/{q0['id']}", json={"status": "bogus"}).status_code == 400
    csv_text = cl.get(f"/api/cases/{c}/templates/checklist.csv").text
    assert "UTR found in m3" in csv_text
    con = db_of(env)
    folder_id = con.execute("SELECT id FROM finding_folders WHERE name='Payment trail (UPI / bank / wallets)'").fetchone()[0]
    con.close()
    fr = cl.post(f"/api/cases/{c}/findings", json={"folder_id": folder_id, "target": {"kind": "item", "item_id": 3},
                                                     "title": "UTR"}, headers=HDR)
    assert fr.status_code in (200, 201), fr.text

    rm = cl.post(f"/api/cases/{c}/templates/applications/{app['id']}/remove", headers=HDR)
    assert rm.status_code == 200, rm.text
    rem = rm.json()["removal"]
    assert len(rem["keyword_lists"]) == len(ch["keyword_lists"]) and len(rem["rules"]) == len(ch["rules"])
    assert any(k.get("folder") == folder_id for k in rem["kept"])
    assert rem["checklist"][0]["answer"] == "UTR found in m3"
    con = db_of(env)
    assert con.execute("SELECT COUNT(*) FROM keyword_lists").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM keywords").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM keyword_hits").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM automation_rules WHERE name LIKE '[Cyber financial fraud]%'").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM finding_folders WHERE id=?", (folder_id,)).fetchone()[0] == 1
    assert con.execute("SELECT COUNT(*) FROM tpl_checklist").fetchone()[0] == 0
    acts = [r[0] for r in con.execute("SELECT action FROM audit WHERE action LIKE 'template.%' ORDER BY id")]
    assert acts.count("template.apply") == 2 and acts.count("template.remove") == 2
    assert "template.checklist.update" in acts
    con.close()
    assert cl.post(f"/api/cases/{c}/templates/applications/{app['id']}/remove").status_code == 409


def test_partial_apply_rules_only_creates_needed_lists(env):
    cl, c = env["client"], env["c"]
    body = {"template_id": "ndps-narcotics", "run_now": False,
            "include": {"keyword_lists": False, "rules": True, "report_sections": False, "checklist": False}}
    pv = cl.post(f"/api/cases/{c}/templates/preview", json=body).json()
    refs = {x["ref"] for x in pv["keyword_lists"]}
    assert "ndps-context" not in refs and "substances-en" in refs
    app = cl.post(f"/api/cases/{c}/templates/apply", json=body).json()
    assert {x["ref"] for x in app["changes"]["keyword_lists"]} == refs
    assert app["changes"]["folders"] == [] and app["changes"]["checklist"]["added"] == 0
    assert app["run_started"] is False
    con = db_of(env)
    rules = con.execute("SELECT name, enabled, condition FROM automation_rules").fetchall()
    assert len(rules) == 4
    assert any(json.loads(r["condition"])["type"] == "search" for r in rules)
    assert any(not r["enabled"] for r in rules)          # disabled-by-default rules stay disabled
    con.close()


def test_test_on_case_reports_hit_counts(env):
    cl, c = env["client"], env["c"]
    r = cl.get(f"/api/cases/{c}/templates/cyber-financial-fraud/test").json()
    assert r["docs"] == 5 and not r["partial"]
    by = {x["term"]: x for x in r["terms"]}
    assert by["otp bata do"]["docs_hit"] == 1
    assert by["otp"]["docs_hit"] == 2 and by["otp"]["strength"] == "context"
    assert r["strong_docs_hit"] == 1          # only the scam text: bank OTP warnings / UTR lines are context
    ndps = cl.get(f"/api/cases/{c}/templates/ndps-narcotics/test").json()
    hit = {x["term"]: x["docs_hit"] for x in ndps["terms"]}
    assert hit["माल"] == 1                     # the word, not 'मालिक'


# ------------------------------------------------------------------------------------------------ user library
def test_user_library_import_copy_export_delete(env, tmp_path):
    cl = env["client"]
    src = cl.get("/api/templates/data-theft-insider").json()["template"]
    exp = cl.get("/api/templates/data-theft-insider/export")
    assert exp.status_code == 200 and json.loads(exp.content) == src
    assert exp.headers["x-template-sha256"] == S.sha256_of(src)

    mine = dict(src, id="my-insider", name="My insider", version="1.1.0")
    mine["packs"] = [dict(src["packs"][0], terms=src["packs"][0]["terms"] + ["exfil drive"])] + src["packs"][1:]
    r = cl.post("/api/templates", json={"template": json.dumps(mine), "import": True}, headers=HDR)
    assert r.status_code == 200, r.text and r.json()["source"] == "user"
    assert cl.post("/api/templates", json={"template": mine}).status_code == 409
    assert cl.post("/api/templates", json={"template": mine, "replace": True}).status_code == 200
    assert cl.post("/api/templates/validate", json={"template": {"id": "x"}}).json()["ok"] is False

    # override a bundled template, then delete the override -> bundled restored
    over = dict(src, version="1.0.1-local")
    r = cl.post("/api/templates", json={"template": over})
    assert r.json()["overrides_bundled"] is True and r.json()["version"] == "1.0.1-local"
    d = cl.delete("/api/templates/data-theft-insider").json()
    assert d["restored"]["source"] == "bundled"
    assert cl.delete("/api/templates/ndps-narcotics").status_code == 404     # bundled cannot be deleted

    cp = cl.post("/api/templates/ndps-narcotics/copy", json={"id": "ndps-local", "name": "NDPS (district)"})
    assert cp.status_code == 200 and cp.json()["name"] == "NDPS (district)"
    assert cl.post("/api/templates/ndps-narcotics/copy", json={"id": "ndps-local"}).status_code == 409
    audit = cl.get("/api/templates/audit").json()["items"]
    assert {"template.import", "template.save", "template.delete", "template.copy"} <= {a["action"] for a in audit}

    # a corrupt user file is reported, not fatal
    with open(os.path.join(S.user_dir(), "broken.json"), "w") as f:
        f.write("{not json")
    items = cl.get("/api/templates").json()["items"]
    assert any(x["id"] == "broken" and x.get("error") for x in items)

    # applying a user template records source 'user' and its hash
    app = cl.post(f"/api/cases/{env['c']}/templates/apply", json={"template_id": "my-insider", "run_now": False}).json()
    assert app["source"] == "user" and app["sha256"] == S.sha256_of(S.validate(mine))


def test_reader_edition_cannot_apply(env, monkeypatch):
    monkeypatch.setenv("CASE_ANALYSER_EDITION", "reader")
    cl, c = env["client"], env["c"]
    r = cl.post(f"/api/cases/{c}/templates/apply", json={"template_id": "ndps-narcotics"})
    assert r.status_code == 403
    assert cl.get("/api/templates").status_code == 200


def test_read_only_case_blocks_apply_allows_test(env):
    con = db_of(env)
    con.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES ('read_only', '1')")
    con.commit()
    con.close()
    cl, c = env["client"], env["c"]
    assert cl.post(f"/api/cases/{c}/templates/apply", json={"template_id": "ndps-narcotics"}).status_code == 403
    assert cl.get(f"/api/cases/{c}/templates/ndps-narcotics/test").status_code == 200


def test_plan_handles_missing_pack_lists_gracefully(env):
    """A rule whose packs cannot be resolved is skipped and reported, the rest still applies."""
    t = S.bundled()["ndps-narcotics"]
    with _nullcase(env["path"]) as case:
        con = case.db
        bad = dict(t, rules=[dict(t["rules"][0], condition={"type": "keyword_pack", "packs": ["substances-en"]})])
        inc = {"keyword_lists": False, "rules": True, "report_sections": False, "checklist": False}
        orig = TP._list_specs
        try:
            TP._list_specs = lambda tt: []                     # simulate: no lists could be made
            out = TP.apply_template(con, {"template": bad, "sha256": "x", "source": "user"}, inc, "QA")
        finally:
            TP._list_specs = orig
        assert out["changes"]["rules"] == [] and out["changes"]["skipped"]
        con.rollback()


class _nullcase:
    def __init__(self, path):
        self.case = Case(path)

    def __enter__(self):
        return self.case

    def __exit__(self, *a):
        self.case.close()
