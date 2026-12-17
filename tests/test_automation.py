"""Automation rules (docs/FEATURES_B1.md §4): default rules, CRUD + validation + audit, actions (tag,
finding_folder, alert), idempotency, run log, insights, broken-rule isolation, and the after-ingest run through a
real (detached) ingest started by the API."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import automation as AU
from analyser.features import hashlib_store as L

T0 = 1710000000.0
HDR = {"X-Examiner": "Examiner One"}
DEFAULT_NAMES = ["Known-bad hash hits → finding folder 'Known-bad hash matches' (key)",
                 "Card numbers → tag 'Financial'", "Crypto wallets → tag 'Crypto'"]


def build_case(ws, n_extra_bad: int = 0) -> Case:
    case = Case.create(str(ws), "Auto Case", "", "QA")
    db = case.db
    cust = case.custodian_id("Alice")
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status, manifest_sha256) "
               "VALUES (1, 'Phone', '/src/phone', ?, ?, 'done', ?)", (cust, T0, "cd" * 32))
    db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, is_dir, category, custodian_id) "
               "VALUES (1, 1, 'ev1:/', 'Phone', '', 1, 'Folder', ?)", (cust,))
    texts = {2: "card 4111 1111 1111 1111", 3: "visa 4111111111111111 cocaine", 4: "btc wallet", 5: "eth wallet",
             6: "cocaine shipment tuesday", 7: "known bad picture", 8: "kernel32", 9: "plain notes"}
    for iid, text in texts.items():
        b = text.encode()
        db.execute("INSERT INTO items(id, evidence_id, parent_id, custodian_id, vpath, name, ext, size, category, "
                   "mtime, md5, sha1, sha256, text_len) VALUES (?,1,1,?,?,?,'txt',?,'Text',?,?,?,?,?)",
                   (iid, cust, f"ev1:/f{iid}.txt", f"f{iid}.txt", len(b), T0 + iid, hashlib.md5(b).hexdigest(),
                    hashlib.sha1(b).hexdigest(), hashlib.sha256(b).hexdigest(), len(text)))
        db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,'')", (iid, f"f{iid}.txt", text))
    for k in range(n_extra_bad):
        iid = 100 + k
        db.execute("INSERT INTO items(id, evidence_id, parent_id, custodian_id, vpath, name, ext, size, category, "
                   "sha256) VALUES (?,1,1,?,?,?,'bin',1,'Other',?)",
                   (iid, cust, f"ev1:/bad/{iid}.bin", f"{iid}.bin", hashlib.sha256(str(iid).encode()).hexdigest()))
        db.execute("INSERT INTO hash_hits(item_id, set_uid, set_name, category, matched_on, matched_at) "
                   "VALUES (?, 'u-pv', 'Project VIC', 'known_bad', 'sha256', ?)", (iid, T0))
    db.executemany("INSERT INTO entities(id, type, value, display) VALUES (?,?,?,?)",
                   [(1, "card", "4111111111111111", "4111 1111 1111 1111"), (2, "btc", "1boat", "1Boat"),
                    (3, "eth", "0xabc", "0xAbc")])
    db.executemany("INSERT INTO entity_hits(entity_id, item_id, count) VALUES (?,?,1)",
                   [(1, 2), (1, 3), (2, 4), (3, 5)])
    db.execute("INSERT INTO keyword_lists(id, name, created_at) VALUES (1, 'Drugs', ?)", (T0,))
    db.execute("INSERT INTO keywords(id, list_id, term) VALUES (1, 1, 'cocaine')")
    db.executemany("INSERT INTO keyword_hits(keyword_id, item_id, count, snippet) VALUES (1, ?, 1, 'cocaine')",
                   [(3,), (6,)])
    db.executemany("INSERT INTO hash_hits(item_id, set_uid, set_name, category, matched_on, label, matched_at) "
                   "VALUES (?,?,?,?,?,?,?)",
                   [(2, "u-pv", "Project VIC", "known_bad", "sha1", "Category 1", T0),
                    (7, "u-pv", "Project VIC", "known_bad", "sha256", "Category 1", T0),
                    (8, "u-nsrl", "NSRL", "known_good", "sha1", None, T0)])
    db.commit()
    return case


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "appdata"))
    case = build_case(tmp_path / "ws")
    cid, path = case.id, case.path
    case.close()
    with TestClient(create_app(str(tmp_path / "ws"))) as client:
        yield {"client": client, "c": cid, "path": path}


def db_of(env):
    con = sqlite3.connect(os.path.join(env["path"], "case.db"))
    con.row_factory = sqlite3.Row
    return con


def audits(env, action):
    con = db_of(env)
    try:
        return [(r["actor"], json.loads(r["detail"]) if r["detail"] else None)
                for r in con.execute("SELECT actor, detail FROM audit WHERE action=? ORDER BY id", (action,))]
    finally:
        con.close()


def run(env, rule_ids=None):
    client, c = env["client"], env["c"]
    r = client.post(f"/api/cases/{c}/automation/run", json={} if rule_ids is None else {"rule_ids": rule_ids},
                    headers=HDR)
    assert r.status_code == 200, r.text
    jid, end = r.json()["job_id"], time.time() + 120
    while time.time() < end:
        j = client.get(f"/api/cases/{c}/jobs/{jid}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            assert j["status"] == "done", j
            assert j["kind"] == "automation"
            return {x["rule_id"]: x for x in j["result"]["rules"]}, j
        time.sleep(0.05)
    raise AssertionError("automation job did not finish")


def rules(env) -> dict:
    r = env["client"].get(f"/api/cases/{env['c']}/automation/rules", headers=HDR)
    assert r.status_code == 200, r.text
    return {x["name"]: x for x in r.json()}


# ============================================================================ defaults / CRUD
def test_default_rules_seeded_once(env):
    rs = rules(env)
    assert list(rs) == DEFAULT_NAMES
    assert [rs[n]["enabled"] for n in DEFAULT_NAMES] == [True, False, False]
    kb = rs[DEFAULT_NAMES[0]]
    assert kb["condition"] == {"type": "hash", "category": "known_bad"}
    assert kb["action"] == {"type": "finding_folder", "folder_name": "Known-bad hash matches", "significance": "key"}
    assert kb["last_run"] is None and kb["summary"] and kb["created_at"].endswith("Z")
    assert rs[DEFAULT_NAMES[1]]["condition"] == {"type": "entity_type", "entity_type": "card"}
    assert rs[DEFAULT_NAMES[2]]["condition"]["request"]["filters"] == {"entity_type": ["btc", "eth"]}
    assert list(rules(env)) == DEFAULT_NAMES                         # idempotent
    con = db_of(env)
    assert con.execute("SELECT COUNT(*) FROM case_info WHERE key='automation_seeded'").fetchone()[0] == 1
    assert AU.ensure_seeded(con) is False and con.execute("SELECT COUNT(*) FROM automation_rules").fetchone()[0] == 3
    con.close()
    seed = audits(env, "automation.seed")
    assert len(seed) == 1 and seed[0][0] == "Examiner One" and len(seed[0][1]["rules"]) == 3


@pytest.mark.parametrize("body,frag", [
    ({}, "name is required"),
    ({"name": "x", "condition": {"type": "nope"}, "action": {"type": "alert", "message": "m"}}, "condition.type"),
    ({"name": "x", "condition": {"type": "hash", "category": "evil"}, "action": {"type": "alert", "message": "m"}},
     "condition.category"),
    ({"name": "x", "condition": {"type": "keyword_list", "list_id": 99}, "action": {"type": "alert", "message": "m"}},
     "Keyword list not found"),
    ({"name": "x", "condition": {"type": "search", "request": {"q": "hash:purple"}},
      "action": {"type": "alert", "message": "m"}}, "Invalid search"),
    ({"name": "x", "condition": {"type": "search", "request": {"filters": {"date_from": "garbage"}}},
      "action": {"type": "alert", "message": "m"}}, "Invalid date"),
    ({"name": "x", "condition": {"type": "entity_type", "entity_type": ""},
      "action": {"type": "alert", "message": "m"}}, "entity_type"),
    ({"name": "x", "condition": {"type": "hash", "category": "known_bad"}, "action": {"type": "tag", "tag_id": 99}},
     "Tag not found"),
    ({"name": "x", "condition": {"type": "hash", "category": "known_bad"}, "action": {"type": "finding_folder"}},
     "folder_name"),
    ({"name": "x", "condition": {"type": "hash", "category": "known_bad"},
      "action": {"type": "finding_folder", "folder_name": "F", "significance": "huge"}}, "significance"),
    ({"name": "x", "condition": {"type": "hash", "category": "known_bad"},
      "action": {"type": "alert", "level": "panic", "message": "m"}}, "level"),
    ({"name": "x", "condition": {"type": "hash", "category": "known_bad"}, "action": {"type": "alert"}}, "message"),
    ({"name": "x", "condition": {"type": "hash", "category": "known_bad"}, "action": {"type": "delete"}},
     "action.type"),
])
def test_rule_validation(env, body, frag):
    r = env["client"].post(f"/api/cases/{env['c']}/automation/rules", json=body)
    assert r.status_code == 400 and frag in r.json()["detail"], r.text


def test_rule_crud_and_audit(env):
    client, c = env["client"], env["c"]
    tag = client.post(f"/api/cases/{c}/tags", json={"name": "Drugs"}).json()
    r = client.post(f"/api/cases/{c}/automation/rules", headers=HDR, json={
        "name": "Drug words → tag", "enabled": False, "condition": {"type": "keyword_list", "list_id": 1},
        "action": {"type": "tag", "tag_id": tag["id"]}})
    assert r.status_code == 200, r.text
    rule = r.json()
    assert rule["enabled"] is False and rule["action"] == {"type": "tag", "tag_id": tag["id"], "tag_name": "Drugs"}
    assert rule["condition"] == {"type": "keyword_list", "list_id": 1}
    assert list(rules(env))[:3] == DEFAULT_NAMES                     # first use also seeded the defaults
    r = client.put(f"/api/cases/{c}/automation/rules/{rule['id']}", headers=HDR,
                   json={"enabled": True, "name": "Drug words"})
    assert r.status_code == 200 and r.json()["enabled"] is True and r.json()["name"] == "Drug words"
    upd = audits(env, "automation.rule.update")
    assert upd[-1][0] == "Examiner One" and upd[-1][1]["changes"]["enabled"] == {"before": False, "after": True}
    assert client.put(f"/api/cases/{c}/automation/rules/{rule['id']}", json={"action": {"type": "x"}}).status_code \
        == 400
    assert client.put(f"/api/cases/{c}/automation/rules/999", json={"enabled": True}).status_code == 404
    run(env, [rule["id"]])
    assert client.delete(f"/api/cases/{c}/automation/rules/{rule['id']}", headers=HDR).json() == {"ok": True}
    assert client.delete(f"/api/cases/{c}/automation/rules/{rule['id']}").status_code == 404
    d = audits(env, "automation.rule.delete")
    assert d[0][1]["name"] == "Drug words" and d[0][1]["runs_deleted"] == 1
    assert audits(env, "automation.rule.create")[0][1]["condition"] == {"type": "keyword_list", "list_id": 1}
    assert client.post(f"/api/cases/{c}/automation/run", json={"rule_ids": [999]}).status_code == 404


# ============================================================================ actions
def test_tag_actions_bind_tag_and_are_idempotent(env):
    client, c = env["client"], env["c"]
    rs = rules(env)
    card, crypto = rs[DEFAULT_NAMES[1]], rs[DEFAULT_NAMES[2]]
    client.put(f"/api/cases/{c}/automation/rules/{card['id']}", json={"enabled": True})
    res, job = run(env)                                   # all enabled rules: known-bad + cards
    assert set(res) == {rs[DEFAULT_NAMES[0]]["id"], card["id"]}
    out = res[card["id"]]
    assert out["matched"] == 2 and out["result"]["tagged"] == 2 and out["result"]["tag_created"] is True
    con = db_of(env)
    tid = con.execute("SELECT id FROM tags WHERE name='Financial'").fetchone()[0]
    tagged = con.execute("SELECT item_id, by_user, note FROM item_tags WHERE tag_id=? ORDER BY item_id",
                         (tid,)).fetchall()
    assert [r[0] for r in tagged] == [2, 3]
    assert tagged[0][1] == "automation:Card numbers → tag 'Financial'" and "Card numbers" in tagged[0][2]
    con.close()
    assert rules(env)[DEFAULT_NAMES[1]]["action"]["tag_id"] == tid         # bound to the created tag
    again, _ = run(env, [card["id"]])
    assert again[card["id"]]["result"]["tagged"] == 0 and again[card["id"]]["result"]["already_tagged"] == 2
    cr, _ = run(env, [crypto["id"]])                     # explicit rule_ids run a disabled rule too
    assert cr[crypto["id"]]["matched"] == 2
    con = db_of(env)
    assert [r[0] for r in con.execute("SELECT it.item_id FROM item_tags it JOIN tags t ON t.id=it.tag_id "
                                      "WHERE t.name='Crypto' ORDER BY 1")] == [4, 5]
    con.close()
    assert [a[1]["count"] for a in audits(env, "tag.add")] == [2, 2]
    assert audits(env, "tag.create")[0][0] == "automation:Card numbers → tag 'Financial'"
    runs = audits(env, "automation.run")
    assert all(a[1]["triggered_by"] == "Examiner One" and a[1]["trigger"] == "manual" for a in runs)


def test_finding_folder_action(env):
    client, c = env["client"], env["c"]
    kb = rules(env)[DEFAULT_NAMES[0]]
    res, _ = run(env, [kb["id"]])
    out = res[kb["id"]]
    assert out["matched"] == 2 and out["result"]["created"] == 2 and out["result"]["folder_created"] is True
    con = db_of(env)
    f = con.execute("SELECT f.*, ff.name AS folder FROM findings f JOIN finding_folders ff ON ff.id=f.folder_id "
                    "ORDER BY f.item_id").fetchall()
    assert [(r["item_id"], r["title"], r["significance"], r["folder"]) for r in f] == \
        [(2, "f2.txt", "key", "Known-bad hash matches"), (7, "f7.txt", "key", "Known-bad hash matches")]
    for r in f:
        assert r["created_by"] == f"automation:{DEFAULT_NAMES[0]}" and r["target_kind"] == "item"
        assert r["comment"] == f"Created by automation rule '{DEFAULT_NAMES[0]}'"
        p = json.loads(r["provenance"])
        it = con.execute("SELECT * FROM items WHERE id=?", (r["item_id"],)).fetchone()
        assert (p["item_id"], p["vpath"], p["size"], p["md5"], p["sha1"], p["sha256"], p["mime"], p["category"]) == \
            (it["id"], it["vpath"], it["size"], it["md5"], it["sha1"], it["sha256"], it["mime"], it["category"])
        assert p["evidence"] == {"id": 1, "label": "Phone", "source_root": "/src/phone", "manifest_sha256": "cd" * 32}
        assert p["custodian"] == "Alice" and p["times"]["mtime"] and p["captured_at"] and p["tool_version"]
    fc = audits(env, "finding.create")
    assert len(fc) == 2 and fc[0][0] == f"automation:{DEFAULT_NAMES[0]}" and fc[0][1]["item_sha256"]
    from analyser.features import findings as fmod
    if hasattr(fmod, "alloc_ids"):            # ids come from the findings allocator (never reused)
        for t in ("findings", "finding_folders"):
            hw = con.execute("SELECT value FROM case_info WHERE key=?", (f"seq.{t}",)).fetchone()
            assert hw and int(hw[0]) == con.execute(f"SELECT MAX(id) FROM {t}").fetchone()[0]
    assert audits(env, "finding.folder.create")[0][1]["name"] == "Known-bad hash matches"
    # idempotent; an item already bookmarked in the folder (by the examiner) is skipped
    folder = f[0]["folder_id"]
    con.execute("INSERT INTO hash_hits(item_id, set_uid, set_name, category, matched_on, matched_at) "
                "VALUES (9, 'u-pv', 'Project VIC', 'known_bad', 'md5', 0)")
    con.execute("INSERT INTO findings(folder_id, title, target_kind, item_id, provenance, created_at, created_by) "
                "VALUES (?, 'mine', 'item', 9, '{}', 0, 'Examiner One')", (folder,))
    con.commit()
    res, _ = run(env, [kb["id"]])
    assert res[kb["id"]]["matched"] == 3 and res[kb["id"]]["result"]["created"] == 0
    assert res[kb["id"]]["result"]["skipped_existing"] == 3
    assert con.execute("SELECT COUNT(*) FROM findings").fetchone()[0] == 3
    assert con.execute("SELECT COUNT(*) FROM finding_folders").fetchone()[0] == 1
    con.close()
    items = client.post(f"/api/cases/{c}/search", json={"q": "hash:known_bad"}).json()["items"]
    assert all(i["finding_count"] >= 1 for i in items)


def test_finding_cap_per_run(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "appdata"))
    case = build_case(tmp_path / "ws", n_extra_bad=520)
    con = case.db
    AU.ensure_seeded(con)
    con.commit()
    rule = AU.load_rules(con)[0]
    out = AU.run_rule(con, rule, "manual")
    con.commit()
    assert out["matched"] == 522 and out["result"]["created"] == 500 and out["result"]["not_created_limit"] == 22
    out = AU.run_rule(con, AU.load_rules(con)[0], "manual")
    con.commit()
    assert out["result"]["created"] == 22 and out["result"]["skipped_existing"] == 500
    assert tuple(con.execute("SELECT COUNT(*), COUNT(DISTINCT item_id) FROM findings").fetchone()) == (522, 522)
    pos = [r[0] for r in con.execute("SELECT position FROM findings ORDER BY position")]
    assert pos == list(range(522))
    case.close()


def test_alert_action_becomes_insight(env):
    client, c = env["client"], env["c"]
    r = client.post(f"/api/cases/{c}/automation/rules", headers=HDR, json={
        "name": "Drug terms", "condition": {"type": "keyword_list", "list_id": 1},
        "action": {"type": "alert", "level": "alert", "message": "Drug terms found in {count} items"}})
    rid = r.json()["id"]
    res, _ = run(env, [rid])
    assert res[rid]["matched"] == 2 and res[rid]["result"] == {"level": "alert", "message":
                                                                "Drug terms found in {count} items"}
    ins = client.get(f"/api/cases/{c}/overview").json()["insights"]
    hit = [i for i in ins if i["title"] == "Drug terms found in 2 items"]
    assert len(hit) == 1 and hit[0]["level"] == "alert" and "Drug terms" in hit[0]["detail"]
    assert hit[0]["action"] == {"view": "search", "params": {"filters": {"keyword_list": [1]}}}
    client.put(f"/api/cases/{c}/automation/rules/{rid}", json={"enabled": False})
    ins = client.get(f"/api/cases/{c}/overview").json()["insights"]
    assert not [i for i in ins if i["title"].startswith("Drug terms")]


def test_runs_log_and_broken_rule_isolation(env):
    client, c = env["client"], env["c"]
    rules(env)
    con = db_of(env)        # a stored rule that became invalid (bypassing validation) must not stop the others
    con.execute("INSERT INTO automation_rules(name, enabled, condition, action, created_at) VALUES "
                "('broken', 1, ?, ?, 0)", (json.dumps({"type": "search", "request": {"q": "hash:purple"}}),
                                           json.dumps({"type": "alert", "level": "warn", "message": "x"})))
    con.commit()
    con.close()
    res, job = run(env)
    broken = [x for x in res.values() if x["name"] == "broken"][0]
    assert "hash:" in broken["error"] and broken["matched"] == 0
    assert any(x["name"] == DEFAULT_NAMES[0] and x["result"]["created"] == 2 for x in res.values())
    assert "1 failed" in job["message"]
    runs = client.get(f"/api/cases/{c}/automation/runs", params={"limit": 1}).json()
    assert len(runs) == 1 and runs[0]["rule_name"] == "broken" and runs[0]["trigger"] == "manual"
    assert runs[0]["detail"]["result"]["error"] and runs[0]["at"].endswith("Z")
    allr = client.get(f"/api/cases/{c}/automation/runs").json()
    assert [r["rule_name"] for r in allr] == ["broken", DEFAULT_NAMES[0]]
    assert allr[1]["matched"] == 2 and allr[1]["detail"]["sample_item_ids"] == [2, 7]


# ============================================================================ after ingest (API, detached process)
def test_after_ingest_via_api(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "appdata"))
    src = tmp_path / "evidence"
    (src / "docs").mkdir(parents=True)
    bad = b"contraband image bytes " * 50
    (src / "docs" / "img_0001.bin").write_bytes(bad)
    (src / "docs" / "notes.txt").write_text("payment by card 4111 1111 1111 1111 tomorrow", encoding="utf-8")
    (tmp_path / "pv.txt").write_text(hashlib.sha256(bad).hexdigest() + "  img_0001\n")
    L.import_file(str(tmp_path / "pv.txt"), "Project VIC", "known_bad")
    with TestClient(create_app(str(tmp_path / "ws"))) as client:
        c = client.post("/api/cases", json={"name": "Ingest Auto", "examiner": "QA"}).json()["id"]
        r = client.post(f"/api/cases/{c}/evidence", json={"path": str(src), "label": "USB", "custodian": "Bob"},
                        headers=HDR)
        assert r.status_code == 200, r.text
        jid, end, j = r.json()["job_id"], time.time() + 180, None
        while time.time() < end:
            j = client.get(f"/api/cases/{c}/jobs/{jid}").json()
            if j["status"] in ("done", "failed", "cancelled"):
                break
            time.sleep(0.2)
        assert j["status"] == "done", j
        assert j["result"]["hashsets"]["hits"] == 1 and j["result"]["automation"]["rules"] == 1
        f = client.post(f"/api/cases/{c}/search", json={"q": "hash:known_bad"}).json()["items"]
        assert [i["name"] for i in f] == ["img_0001.bin"] and f[0]["finding_count"] == 1
        runs = client.get(f"/api/cases/{c}/automation/runs").json()
        assert [(x["trigger"], x["matched"]) for x in runs] == [("after_ingest", 1)]
        assert runs[0]["detail"]["triggered_by"] == "Examiner One"
        ins = client.get(f"/api/cases/{c}/overview").json()["insights"]
        assert ins[0]["title"] == "1 item matches known-bad set 'Project VIC'"
