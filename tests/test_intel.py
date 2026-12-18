"""Cross-case intelligence + watch lists (analyser/features/intel.py, intel_store.py, watchlists.py).

Two cases sharing an IBAN and a phone number -> hits both ways; card / Aadhaar numbers never stored in full;
opt-out removes identifiers; watch-list regex / alias / identifier matching; audit rows in store and case;
finalise hook; global search; read-only (portable-like) case opts in manually."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import intel as I
from analyser.features import intel_store as S
from analyser.features import watchlists as W

T0 = 1710000000.0
HDR = {"X-Examiner": "Examiner One"}
IBAN = "GB82WEST12345698765432"
PHONE = "+919876543210"
CARD = "4111111111111111"
AADHAAR = "234567890124"


def build(ws, name: str, cust: str, ents: list[tuple[str, str, str]], texts: dict[int, str] | None = None) -> Case:
    case = Case.create(str(ws), name, "", "QA")
    db = case.db
    cid = case.custodian_id(cust)
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status) "
               "VALUES (1, 'Phone', '/src', ?, ?, 'done')", (cid, T0))
    db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, is_dir, category, custodian_id) "
               "VALUES (1, 1, 'ev1:/', 'Phone', '', 1, 'Folder', ?)", (cid,))
    texts = texts or {2: "chat log", 3: "bank statement", 4: "notes"}
    for iid, text in texts.items():
        b = text.encode()
        db.execute("INSERT INTO items(id, evidence_id, parent_id, custodian_id, vpath, name, ext, size, category, "
                   "mtime, sha256, text_len) VALUES (?,1,1,?,?,?,'txt',?,'Text',?,?,?)",
                   (iid, cid, f"ev1:/f{iid}.txt", f"f{iid}.txt", len(b), T0 + iid * 86400,
                    hashlib.sha256(b).hexdigest(), len(text)))
        db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,'')", (iid, f"f{iid}.txt", text))
    for n, (t, v, d) in enumerate(ents, 1):
        db.execute("INSERT INTO entities(id, type, value, display) VALUES (?,?,?,?)", (n, t, v, d))
        db.execute("INSERT INTO entity_hits(entity_id, item_id, count) VALUES (?,?,1)", (n, 2 + (n % 3)))
    db.commit()
    return case


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "appdata"))
    monkeypatch.delenv("CASE_ANALYSER_EDITION", raising=False)
    ws = tmp_path / "ws"
    a = build(ws, "Operation Alpha", "Ravi Mehta",
              [("iban", IBAN, "GB82 WEST 1234 5698 7654 32"), ("phone", PHONE, "+91 98765 43210"),
               ("card", CARD, "4111 1111 1111 1111"), ("aadhaar", AADHAAR, "XXXX XXXX 0124"),
               ("email", "only.alpha@example.com", "only.alpha@example.com"), ("person", "Ravi Mehta", "Ravi Mehta")],
              {2: "meeting with Ravi Mehta about the shipment", 3: "invoice INV-2024-0042 paid", 4: "notes"})
    b = build(ws, "Operation Bravo", "Laura Finch",
              [("iban", IBAN, "GB82WEST12345698765432"), ("phone", PHONE, "9876543210"),
               ("card", CARD, "4111-1111-1111-1111"), ("aadhaar", AADHAAR, "XXXX XXXX 0124"),
               ("email", "only.bravo@example.com", "only.bravo@example.com")])
    out = {"a": a.id, "b": b.id, "pa": a.path, "pb": b.path, "ws": str(ws)}
    a.close()
    b.close()
    with TestClient(create_app(str(ws))) as client:
        out["client"] = client
        yield out


def case_audit(path: str, prefix: str) -> list[sqlite3.Row]:
    con = sqlite3.connect(os.path.join(path, "case.db"))
    con.row_factory = sqlite3.Row
    try:
        return con.execute("SELECT * FROM audit WHERE action LIKE ? ORDER BY id", (prefix + "%",)).fetchall()
    finally:
        con.close()


def store_rows(sql: str, args=()) -> list:
    con = sqlite3.connect(S.store_path())
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def finalise(path: str):
    case = Case(path)
    try:
        r1 = I.on_ingest_finalise(case, "QA")
        r2 = W.on_ingest_finalise(case, "QA")
        case.db.commit()
        return r1, r2
    finally:
        case.close()


def test_cross_case_hits_both_ways(env):
    c = env["client"]
    assert finalise(env["pa"])[0]["shared"] is True
    r1, _ = finalise(env["pb"])
    assert r1["indexed"] >= 4 and r1["seen_in_other_cases"] == 4      # iban, phone, card, aadhaar
    for me, other in (("a", "Operation Bravo"), ("b", "Operation Alpha")):
        h = c.get(f"/api/intel/cases/{env[me]}/hits", headers=HDR).json()
        types = {x["type"] for x in h["hits"]}
        assert types == {"iban", "phone", "card", "aadhaar"}
        assert all(x["other_cases"][0]["name"] == other for x in h["hits"])
        o = h["hits"][0]["other_cases"][0]
        assert o["openable"] is True and o["case_id"] and o["items"] >= 1 and o["custodians"]
        card = next(x for x in h["hits"] if x["type"] == "card")
        assert card["value"].endswith("1111") and CARD not in card["value"]
    seen = c.get(f"/api/intel/cases/{env['a']}/seen", headers=HDR).json()
    assert len(seen["entities"]) == 4
    # match on demand: audited in the store and the case
    m = c.post(f"/api/intel/cases/{env['a']}/match", headers=HDR).json()
    assert len(m["hits"]) == 4
    assert store_rows("SELECT COUNT(*) FROM audit WHERE action='intel.match'")[0][0] >= 3
    assert case_audit(env["pb"], "intel.register")


def test_full_numbers_never_stored(env):
    finalise(env["pa"])
    finalise(env["pb"])
    raw = open(S.store_path(), "rb").read()
    for p in (S.store_path() + "-wal",):
        if os.path.exists(p):
            raw += open(p, "rb").read()
    assert CARD.encode() not in raw and AADHAAR.encode() not in raw
    rows = store_rows("SELECT type, key, display, last4 FROM idents WHERE type IN ('card','aadhaar')")
    assert rows and all(k.startswith("h:") and l4 in ("1111", "0124") for _, k, _, l4 in rows)
    assert all(CARD not in d and AADHAAR not in d for _, _, d, _ in rows)
    assert store_rows("SELECT COUNT(*) FROM idents WHERE type='iban' AND key=?", (IBAN,))[0][0] == 2


def test_opt_out_removes_identifiers(env):
    c = env["client"]
    finalise(env["pa"])
    finalise(env["pb"])
    key_b = c.get(f"/api/intel/cases/{env['b']}/status").json()["case_key"]
    assert store_rows("SELECT COUNT(*) FROM idents WHERE case_key=?", (key_b,))[0][0] > 0
    r = c.post(f"/api/intel/cases/{env['b']}/share", json={"share": False}, headers=HDR).json()
    assert r["identifiers_removed"] > 0
    assert store_rows("SELECT COUNT(*) FROM idents WHERE case_key=?", (key_b,))[0][0] == 0
    assert c.get(f"/api/intel/cases/{env['a']}/hits").json()["hits"] == []
    st = c.get(f"/api/intel/cases/{env['b']}/status").json()
    assert st["shared"] is False and st["explicit"] is True
    # the choice is remembered: the next finalise does not re-register
    assert finalise(env["pb"])[0]["shared"] is False
    assert store_rows("SELECT COUNT(*) FROM idents WHERE case_key=?", (key_b,))[0][0] == 0
    acts = [a for (a,) in store_rows("SELECT action FROM audit")]
    assert "intel.unregister" in acts
    c.post(f"/api/intel/cases/{env['b']}/share", json={"share": True}, headers=HDR)
    assert len(c.get(f"/api/intel/cases/{env['a']}/hits").json()["hits"]) == 4


def test_not_openable_case_shows_name_only(env, tmp_path):
    c = env["client"]
    finalise(env["pa"])
    finalise(env["pb"])
    con = sqlite3.connect(S.store_path())
    con.execute("UPDATE cases SET path=? WHERE name='Operation Bravo'", (str(tmp_path / "gone.case"),))
    con.commit()
    con.close()
    o = c.get(f"/api/intel/cases/{env['a']}/hits").json()["hits"][0]["other_cases"][0]
    assert o["name"] == "Operation Bravo" and o["openable"] is False
    assert "items" not in o and "custodians" not in o and "path" not in o


def test_global_search(env):
    c = env["client"]
    finalise(env["pa"])
    finalise(env["pb"])
    r = c.get("/api/intel/search", params={"q": "+91 98765 43210", "c": env["a"]}, headers=HDR).json()
    res = [x for x in r["results"] if x["type"] == "phone"]
    assert res and len(res[0]["cases"]) == 2 and any(o.get("this_case") for o in res[0]["cases"])
    r = c.get("/api/intel/search", params={"q": "4111 1111 1111 1111"}).json()
    assert any(x["type"] == "card" and len(x["cases"]) == 2 for x in r["results"])
    r = c.get("/api/intel/search", params={"q": "only.bravo"}).json()
    assert r["results"] and r["results"][0]["match"] == "partial"
    assert store_rows("SELECT COUNT(*) FROM audit WHERE action='intel.search'")[0][0] == 3
    assert c.get("/api/intel/search", params={"q": "ab"}).status_code == 400


def test_portable_like_case_needs_manual_opt_in(env):
    c = env["client"]
    con = sqlite3.connect(os.path.join(env["pb"], "case.db"))
    con.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES ('read_only', '1')")
    con.commit()
    con.close()
    finalise(env["pa"])
    st = c.get(f"/api/intel/cases/{env['b']}/status").json()
    assert st["shared"] is False and st["default"] is False and st["read_only"] is True
    assert c.get(f"/api/intel/cases/{env['a']}/hits").json()["hits"] == []
    r = c.post(f"/api/intel/cases/{env['b']}/share", json={"share": True}, headers=HDR)
    assert r.status_code == 200 and r.json()["index"]["identifiers"] >= 4
    assert len(c.get(f"/api/intel/cases/{env['a']}/hits").json()["hits"]) == 4


def test_watchlist_matching_and_actions(env):
    c = env["client"]
    wl = c.post("/api/watchlists", headers=HDR, json={
        "name": "Wanted - fraud ring", "category": "Fraud", "priority": "high", "source": "CID circular 17/2024",
        "tag_name": "Watch list hit", "folder_name": "Watch list hits", "significance": "key"}).json()
    uid = wl["uid"]
    csv_text = ("kind,value,person,note,priority,expires\n"
                "alias,Ravi Mehta,Ravi Mehta,known alias,,\n"
                f"iban,{IBAN},Ravi Mehta,,high,\n"
                "regex,INV-\\d{4}-\\d{4},,invoice numbers,,\n"
                f"card,{CARD},,,,\n"
                "phone,98765 43210,,,,\n"
                "email,nobody@example.org,,,,2020-01-01\n"
                "phone,not a phone,,,,\n")
    imp = c.post(f"/api/watchlists/{uid}/import", json={"csv": csv_text}, headers=HDR).json()
    assert imp["added"] == 6 and imp["invalid_count"] == 1
    ents = c.get(f"/api/watchlists/{uid}/entries").json()
    card = next(e for e in ents if e["kind"] == "card")
    assert card["hashed"] and CARD not in card["value"]
    assert store_rows("SELECT COUNT(*) FROM wl_entries WHERE key=? OR value=?", (CARD, CARD))[0][0] == 0
    bad = c.post(f"/api/watchlists/{uid}/entries", json={"kind": "regex", "value": "("}, headers=HDR)
    assert bad.status_code == 400
    m = c.post(f"/api/watchlists/match/{env['a']}", headers=HDR).json()
    kinds = {h["kind"]: h for h in m["hits"]}
    assert set(kinds) == {"alias", "iban", "regex", "card", "phone"}       # expired email entry not matched
    assert kinds["regex"]["matched"] == "INV-2024-0042" and kinds["regex"]["item_ids"] == [3]
    assert 2 in kinds["alias"]["item_ids"]
    assert CARD not in kinds["card"]["matched"]
    # automation: tag + finding folder in case A
    con = sqlite3.connect(os.path.join(env["pa"], "case.db"))
    tagged = con.execute("SELECT COUNT(*) FROM item_tags it JOIN tags t ON t.id=it.tag_id "
                         "WHERE t.name='Watch list hit'").fetchone()[0]
    folder = con.execute("SELECT COUNT(*) FROM findings f JOIN finding_folders ff ON ff.id=f.folder_id "
                         "WHERE ff.name='Watch list hits'").fetchone()[0]
    con.close()
    assert tagged >= 3 and folder >= 3
    # audited: store + case, with every hit
    a = case_audit(env["pa"], "watchlist.match")
    assert a and len(json.loads(a[-1]["detail"])["matches"]) == len(m["hits"])
    assert store_rows("SELECT COUNT(*) FROM audit WHERE action='watchlist.match'")[0][0] == 1
    # re-run: hits updated (not duplicated), actions idempotent
    m2 = c.post(f"/api/watchlists/match/{env['a']}", headers=HDR).json()
    assert m2["new_hits"] == 0
    hist = c.get("/api/watchlists/hits", params={"case": env["a"]}).json()
    assert len(hist) == len(m["hits"])
    # case B: no alias / regex, but iban / card / phone; matched at finalise
    _, r2 = finalise(env["pb"])
    assert r2["hits"] == 3
    # export: hashed entries masked
    csv_out = c.get(f"/api/watchlists/{uid}/export.csv").text
    assert CARD not in csv_out and "Ravi Mehta" in csv_out
    # insights
    con = sqlite3.connect(os.path.join(env["pa"], "case.db"))
    out = []
    I.intel_insights(con, lambda *a: out.append(a), env["pa"])
    con.close()
    assert any("Watch list 'Wanted - fraud ring'" in x[1] and x[0] == "alert" for x in out)


def test_insights_cross_case(env):
    finalise(env["pa"])
    finalise(env["pb"])
    con = sqlite3.connect(os.path.join(env["pa"], "case.db"))
    out = []
    I.intel_insights(con, lambda *a: out.append(a), env["pa"])
    con.close()
    assert any("appears in 1 other case: Operation Bravo" in x[1] for x in out)


def test_cases_list_and_settings(env):
    c = env["client"]
    finalise(env["pa"])
    lst = c.get("/api/intel/cases").json()
    assert lst[0]["name"] == "Operation Alpha" and lst[0]["case_id"] == env["a"]
    s = c.put("/api/intel/settings", json={"index_ip": True}, headers=HDR).json()
    assert s["index_ip"] is True
    assert c.get("/api/intel/settings").json()["cases_shared"] == 1


def test_search_audit_masks_long_numbers(env):
    c = env["client"]
    finalise(env["pa"])
    c.get("/api/intel/search", params={"q": "4111111111111111", "c": env["a"]}, headers=HDR)
    for (d,) in store_rows("SELECT detail FROM audit WHERE action='intel.search'"):
        assert CARD not in d
    assert I.mask_query("+91 98765 43210") == "+91 98765 43210"
