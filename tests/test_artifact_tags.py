"""Artifact-level tags (single chat messages / calls / locations / web visits) - analyser/features/artifact_tags.py.
Synthetic case built directly in SQLite (no ingest) so the module runs in seconds."""
from __future__ import annotations

import json
import os
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from analyser import edition
from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import artifact_tags as AT
from analyser.features.conversations import make_key

H = {"X-Examiner": "Examiner One"}
T0 = 1709280000.0   # 2024-03-01 08:00 UTC


def _build(ws, name="Tag Case") -> tuple[str, dict]:
    c = Case.create(str(ws), name, examiner="DC Test")
    db = c.db
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1, 'Phone', '/x', 1, 'done')")
    ids = {}
    for iid, nm, cat in ((10, "msgstore.db", "Database"), (11, "history.db", "Database"), (12, "calls.db", "Database")):
        db.execute("INSERT INTO items(id, evidence_id, vpath, name, category, sha256) VALUES (?,1,?,?,?,?)",
                   (iid, f"ev1:/{nm}", nm, cat, f"{iid:064x}"))
    aid = 100
    chats = {"Ravi": [], "Group X": []}
    for chat, n in (("Ravi", 40), ("Group X", 12)):
        for i in range(n):
            who = "Ravi Mehta" if i % 2 else "Sam Okoro"
            text = f"{chat} message {i:02d}" + (" cash ready" if i in (5, 12, 20) else "")
            d = {"chat": chat, "sender": who, "text": text, "app": "WhatsApp"}
            db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES "
                       "(?, 10, 'chat.message', 'Chat', ?, ?, ?, ?)",
                       (aid, T0 + i * 60 + (0 if chat == "Ravi" else 86400), f"{who}: {text}", json.dumps(d),
                        f"table=messages;rowid={aid}"))
            db.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)", (aid, f"{who}: {text}",
                                                                                          f"{who} {text}"))
            chats[chat].append(aid)
            aid += 1
    visits = []
    for i in range(5):
        d = {"url": f"https://example.org/page{i}"}
        db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES "
                   "(?, 11, 'web.visit', 'Web', ?, ?, ?, ?)", (aid, T0 + 3600 * i, f"Visit page{i}", json.dumps(d),
                                                               f"table=urls;rowid={i}"))
        db.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)", (aid, f"Visit page{i}", d["url"]))
        visits.append(aid)
        aid += 1
    calls = []
    for i in range(3):
        d = {"number": f"+44700900{i:03d}", "direction": "out", "duration": 30 + i}
        db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES "
                   "(?, 12, 'call.log', 'Calls', ?, ?, ?, ?)", (aid, T0 + 7200 * i, f"Call {d['number']}", json.dumps(d),
                                                                f"table=calls;rowid={i}"))
        calls.append(aid)
        aid += 1
    db.commit()
    ids.update(ravi=chats["Ravi"], group=chats["Group X"], visits=visits, calls=calls)
    path = c.path
    c.close()
    return path, ids


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws = tmp_path_factory.mktemp("arttags_ws")
    path, ids = _build(ws)
    cid = os.path.basename(path)[: -len(".case")]
    db = sqlite3.connect(f"file:{os.path.join(path, 'case.db')}?mode=ro", uri=True, check_same_thread=False)
    with TestClient(create_app(str(ws))) as client:
        yield {"client": client, "c": cid, "path": path, "ids": ids, "db": db, "ws": str(ws)}
    db.close()


def api(env, method, path, expect=200, case=None, **kw):
    kw.setdefault("headers", H)
    r = env["client"].request(method, f"/api/cases/{case or env['c']}{path}", **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text[:800])
    return r.json()


def q(env, sql, *p):
    return env["db"].execute(sql, p).fetchall()


def _tag(env, name):
    return api(env, "POST", "/tags", json={"name": name})["id"]


RAVI = make_key(10, "Ravi")


def test_tag_by_ids_and_lookup(env):
    rel = _tag(env, "Relevant")
    a, b = env["ids"]["ravi"][5], env["ids"]["ravi"][12]
    r = api(env, "POST", "/artifact-tags/tag", json={"tag_id": rel, "artifact_ids": [a, b, a, 999999], "note": "cash"})
    assert r["matched"] == 2 and r["tagged"] == 2 and r["batch_id"]
    again = api(env, "POST", "/artifact-tags/tag", json={"tag_id": rel, "artifact_ids": [a]})
    assert again["tagged"] == 0                                    # idempotent
    of = api(env, "GET", f"/artifact-tags/of?ids={a},{b},{env['ids']['ravi'][0]}")["tags"]
    assert set(of) == {str(a), str(b)}
    assert of[str(a)][0]["name"] == "Relevant" and of[str(a)][0]["note"] == "cash"
    assert of[str(a)][0]["by_user"] == "Examiner One"
    s = api(env, "GET", "/artifact-tags")
    t = next(x for x in s["tags"] if x["id"] == rel)
    assert t["artifacts"] == 2 and t["items"] == 0 and t["by_type"] == {"chat.message": 2}
    # item-level tag list is unchanged (counts items only)
    assert next(x for x in api(env, "GET", "/tags") if x["id"] == rel)["count"] == 0
    # audited, chained
    au = q(env, "SELECT action, actor, target, detail FROM audit WHERE action='artifact_tag.add' ORDER BY id")
    assert au and au[0][1] == "Examiner One" and au[0][2] == "Relevant"
    d = json.loads(au[0][3])
    assert d["artifacts"] == sorted([a, b]) and d["count"] == 2 and d["note"] == "cash"
    assert q(env, "SELECT COUNT(*) FROM audit_chain")[0][0] >= q(env, "SELECT COUNT(*) FROM audit")[0][0]


def test_bad_requests(env):
    rel = api(env, "GET", "/tags")[0]["id"]
    api(env, "POST", "/artifact-tags/tag", expect=400, json={"tag_id": rel})                   # nothing chosen
    api(env, "POST", "/artifact-tags/tag", expect=400, json={"tag_id": rel, "query": {}})      # empty query
    api(env, "POST", "/artifact-tags/tag", expect=400, json={"tag_id": rel, "query": {"bogus": 1}})
    api(env, "POST", "/artifact-tags/tag", expect=404, json={"tag_id": 98765, "artifact_ids": [100]})
    api(env, "POST", "/artifact-tags/tag", expect=400, json={"artifact_ids": [100]})
    api(env, "POST", "/artifact-tags/tag", expect=404, json={"tag_id": rel, "query": {"conversation": "10:nochat"}})
    api(env, "GET", "/artifact-tags/of?ids=1,x", expect=400)


def test_tag_by_query(env):
    cash = _tag(env, "Cash talk")
    # conversation + text (search language over the message text)
    n = api(env, "GET", f"/artifact-tags/count?conversation={RAVI}&q=cash")["matched"]
    assert n == 3
    r = api(env, "POST", "/artifact-tags/tag", json={"tag_id": cash, "query": {"conversation": RAVI, "q": "cash"}})
    assert r["matched"] == 3 and r["tagged"] == 3
    got = sorted(x[0] for x in q(env, "SELECT artifact_id FROM artifact_tags WHERE tag_id=?", cash))
    assert got == sorted(env["ids"]["ravi"][i] for i in (5, 12, 20))
    # type + date range (web visits in the first two hours)
    web = _tag(env, "Web")
    r = api(env, "POST", "/artifact-tags/tag", json={"tag_id": web, "query": {
        "type": "web.visit", "date_from": "2024-03-01T08:00:00Z", "date_to": "2024-03-01T09:30:00Z"}})
    assert r["matched"] == 2
    # full-text over all artifacts + type list
    assert api(env, "GET", "/artifact-tags/count?q=page3&type=web.visit")["matched"] == 1
    # tag filter inside a query: messages already tagged "Cash talk" that are in the Ravi chat
    assert api(env, "GET", f"/artifact-tags/count?conversation={RAVI}&tag={cash}")["matched"] == 3
    assert api(env, "GET", "/artifact-tags/count?type=call.log&tag=any")["matched"] == 0
    assert api(env, "GET", "/artifact-tags/count?type=call.log&tag=none")["matched"] == 3
    # whole conversation
    assert api(env, "GET", f"/artifact-tags/count?conversation={make_key(10, 'Group X')}")["matched"] == 12


def test_untag_and_undo(env):
    tid = _tag(env, "Temp")
    ids = env["ids"]["group"][:4]
    add = api(env, "POST", "/artifact-tags/tag", json={"tag_id": tid, "artifact_ids": ids})
    assert add["tagged"] == 4
    rm = api(env, "POST", "/artifact-tags/untag", json={"tag_id": tid, "artifact_ids": ids[:2]})
    assert rm["untagged"] == 2
    assert q(env, "SELECT COUNT(*) FROM artifact_tags WHERE tag_id=?", tid)[0][0] == 2
    u = api(env, "POST", f"/artifact-tags/batches/{rm['batch_id']}/undo")
    assert u["restored"] == 2
    assert q(env, "SELECT COUNT(*) FROM artifact_tags WHERE tag_id=?", tid)[0][0] == 4
    api(env, "POST", f"/artifact-tags/batches/{rm['batch_id']}/undo", expect=409)
    api(env, "POST", f"/artifact-tags/batches/{u['batch_id']}/undo", expect=400)
    u2 = api(env, "POST", f"/artifact-tags/batches/{add['batch_id']}/undo")
    assert u2["removed"] == 4
    assert q(env, "SELECT COUNT(*) FROM artifact_tags WHERE tag_id=?", tid)[0][0] == 0
    b = api(env, "GET", "/artifact-tags/batches")["items"]
    assert b[0]["op"] == "undo" and b[0]["undo_of"] == add["batch_id"]
    acts = [r[0] for r in q(env, "SELECT action FROM audit WHERE action LIKE 'artifact_tag.%'")]
    assert "artifact_tag.remove" in acts and acts.count("artifact_tag.undo") == 2


def test_exclusive_group(env):
    con = env["db"]
    if not AT.has_table(con, "tag_groups"):
        pytest.skip("tag groups (bulk tagging) not present")
    hot, cold = _tag(env, "Hot"), _tag(env, "Cold")
    w = sqlite3.connect(os.path.join(env["path"], "case.db"))
    gid = w.execute("INSERT INTO tag_groups(name, exclusive, created_at) VALUES ('Temperature (test)', 1, ?)",
                    (time.time(),)).lastrowid
    w.executemany("INSERT INTO tag_group_members(tag_id, group_id) VALUES (?,?)", [(hot, gid), (cold, gid)])
    w.commit()
    w.close()
    ids = env["ids"]["calls"]
    api(env, "POST", "/artifact-tags/tag", json={"tag_id": hot, "artifact_ids": ids})
    r = api(env, "POST", "/artifact-tags/tag", json={"tag_id": cold, "artifact_ids": ids[:2]})
    assert r["excl_removed"] == 2
    rows = dict(q(env, "SELECT artifact_id, tag_id FROM artifact_tags WHERE tag_id IN (?,?)", hot, cold))
    assert rows == {ids[0]: cold, ids[1]: cold, ids[2]: hot}
    s = api(env, "GET", "/artifact-tags")
    assert next(x for x in s["tags"] if x["id"] == cold).get("exclusive_group") == "Temperature (test)"
    # undo restores the removed sibling exactly
    api(env, "POST", f"/artifact-tags/batches/{r['batch_id']}/undo")
    assert set(dict(q(env, "SELECT artifact_id, tag_id FROM artifact_tags WHERE tag_id IN (?,?)", hot, cold))
               .values()) == {hot}


def test_conversations_and_artifacts_filters(env):
    cash = next(t["id"] for t in api(env, "GET", "/tags") if t["name"] == "Cash talk")
    lst = api(env, "GET", "/conversations")["items"]
    ravi = next(c for c in lst if c["chat"] == "Ravi")
    assert ravi["tagged"] >= 3
    only = api(env, "GET", f"/conversations?tag={cash}")["items"]
    assert [c["chat"] for c in only] == ["Ravi"]
    m = api(env, "GET", f"/conversations/{RAVI}/messages?tag={cash}&page_size=100")
    assert m["total"] == 3 and all(any(t["id"] == cash for t in x["tags"]) for x in m["items"])
    # combined with q
    m2 = api(env, "GET", f"/conversations/{RAVI}/messages?tag={cash}&q=message 12")
    assert m2["total"] == 1
    # anchored window: unfiltered, tagged ones flagged as hits and carry tags
    win = api(env, "GET", f"/conversations/{RAVI}/messages?tag=any&around={env['ids']['ravi'][12]}&page_size=10")
    assert win["total"] == 40 and any(x.get("hit") for x in win["items"])
    assert any(x.get("tags") for x in win["items"]) and any(not x.get("tags") for x in win["items"])
    arts = api(env, "GET", "/artifacts?tag=any&page_size=1000")
    assert arts["total"] == q(env, "SELECT COUNT(DISTINCT artifact_id) FROM artifact_tags")[0][0]
    assert all(x.get("tags") for x in arts["items"])
    assert api(env, "GET", f"/artifacts?tag={cash}&type=chat.message")["total"] == 3


def test_reader_edition_and_read_only(env, monkeypatch, tmp_path):
    rel = next(t["id"] for t in api(env, "GET", "/tags") if t["name"] == "Relevant")
    # reader edition may annotate (READER_CAN_ANNOTATE), like item tags
    monkeypatch.setenv(edition.ENV_VAR, "reader")
    api(env, "POST", "/artifact-tags/tag", json={"tag_id": rel, "artifact_ids": [env["ids"]["visits"][4]]})
    monkeypatch.setattr(edition, "READER_CAN_ANNOTATE", False)
    for p, body in (("/artifact-tags/tag", {"tag_id": rel, "artifact_ids": [100]}),
                    ("/artifact-tags/untag", {"tag_id": rel, "artifact_ids": [100]}),
                    ("/tag-items", {"tag_id": rel, "item_ids": [10]})):
        assert api(env, "POST", p, expect=403, json=body)["detail"] == edition.READER_STRICT_MESSAGE
    monkeypatch.delenv(edition.ENV_VAR)
    # read-only case: every mutation blocked, reads allowed
    path, _ = _build(env["ws"], "Read only copy")
    w = sqlite3.connect(os.path.join(path, "case.db"))
    w.execute("INSERT INTO tags(name, color) VALUES ('R', '#000')")
    w.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES ('read_only', '1')")
    w.commit()
    w.close()
    ro = os.path.basename(path)[: -len(".case")]
    for p, body in (("/artifact-tags/tag", {"tag_id": 1, "artifact_ids": [100]}),
                    ("/artifact-tags/untag", {"tag_id": 1, "artifact_ids": [100]}),
                    ("/artifact-tags/batches/1/undo", {})):
        assert "read-only" in api(env, "POST", p, expect=403, case=ro, json=body)["detail"]
    api(env, "GET", "/artifact-tags", case=ro)
    api(env, "GET", "/artifact-tags/count?type=web.visit", case=ro)
    assert not edition._ALLOWED_RE.match("/artifact-tags/tag")


def test_report_annex_and_xlsx(env, tmp_path):
    from analyser.features.report_render import build_model, normalise_settings, render
    from analyser.features.xlsx_export import normalise, write_xlsx
    c = Case(env["path"])
    try:
        st = normalise_settings({"include": {"tagged_messages": True, "findings": False}, "formats": ["html"]})
        m = build_model(c, st, 1, 1767225600.0)
        sec = next(s for s in m["sections"] if s["anchor"] == "sec-tagged-messages")
        chat = [b for b in sec["blocks"] if b["t"] == "chat"]
        assert chat and any("cash ready" in ln["text"] for b in chat for ln in b["lines"])
        assert any(b["t"] == "table" for b in sec["blocks"])          # web visits as a table
        html = render(m, "html").decode("utf-8")
        assert "Tagged messages and records" in html and "Ravi message 05 cash ready" in html
        # file index lists the chat database
        fi = next(s for s in m["sections"] if s["anchor"] == "sec-file-index")
        assert any(r[0] == "10" for b in fi["blocks"] if b["t"] == "table" for r in b["rows"])
        # deterministic
        assert render(build_model(c, st, 1, 1767225600.0), "html") == render(m, "html")
        # only some tags
        cash = c.db.execute("SELECT id FROM tags WHERE name='Cash talk'").fetchone()[0]
        st2 = normalise_settings({"include": {"tagged_messages": [cash], "findings": False}})
        sec2 = next(s for s in build_model(c, st2, 1, 1767225600.0)["sections"] if s["anchor"] == "sec-tagged-messages")
        assert [b["text"] for b in sec2["blocks"] if b["t"] == "subhead"] == ["Cash talk \u2014 3 records"]
        # off by default
        assert not any(s["anchor"] == "sec-tagged-messages" for s in build_model(
            c, normalise_settings({"include": {"findings": False}}), 1, 1767225600.0)["sections"])
        # Excel: conversations get a Tags column
        import openpyxl
        out = str(tmp_path / "c.xlsx")
        write_xlsx(c, normalise({"kind": "conversations", "params": {"keys": [RAVI]}}), out)
        wb = openpyxl.load_workbook(out, read_only=True)
        ws = next(wb[n] for n in wb.sheetnames if n.startswith("1 "))
        rows = list(ws.iter_rows(values_only=True))
        assert rows[0][-1] == "Tags"
        tagged = [r for r in rows[1:] if r[-1]]
        assert len(tagged) >= 3 and all("Cash talk" in r[-1] for r in tagged if "cash ready" in (r[4] or ""))
        out2 = str(tmp_path / "a.xlsx")
        write_xlsx(c, normalise({"kind": "artifacts", "params": {"tag": "any"}}), out2)
        wb2 = openpyxl.load_workbook(out2, read_only=True)
        n = sum(1 for n in wb2.sheetnames if n != "Source & integrity" for _ in list(wb2[n].iter_rows())[1:])
        assert n == c.db.execute("SELECT COUNT(DISTINCT artifact_id) FROM artifact_tags").fetchone()[0]
    finally:
        c.close()


def test_deleted_artifact_archives_tag_and_finalise_audits(env):
    c = Case(env["path"])
    try:
        aid = env["ids"]["calls"][2]
        tid = c.db.execute("SELECT id FROM tags WHERE name='Relevant'").fetchone()[0]
        c.db.execute("INSERT OR IGNORE INTO artifact_tags(artifact_id, tag_id, note, by_user, at) VALUES (?,?,?,?,?)",
                     (aid, tid, "n", "x", time.time()))
        c.db.commit()
        c.db.execute("DELETE FROM artifacts WHERE id=?", (aid,))          # e.g. re-processing removed the record
        c.db.commit()
        assert c.db.execute("SELECT COUNT(*) FROM artifact_tags WHERE artifact_id=?", (aid,)).fetchone()[0] == 0
        arch = c.db.execute("SELECT tag_name, item_id, type, locator, audited FROM artifact_tags_removed "
                            "WHERE old_artifact_id=?", (aid,)).fetchall()
        arch = [tuple(r) for r in arch]
        assert ("Relevant", 12, "call.log", "table=calls;rowid=2", 0) in arch
        r = AT.on_ingest_finalise(c, "ingest")
        c.db.commit()
        assert r["orphaned"] >= 1
        assert AT.on_ingest_finalise(c, "ingest") is None                    # audited once
        a = c.db.execute("SELECT detail FROM audit WHERE action='artifact_tag.orphaned'").fetchall()
        assert len(a) == 1 and json.loads(a[0][0])["by_tag"].get("Relevant", 0) >= 1
        # deleting a tag cascades to artifact tags
        t = c.db.execute("INSERT INTO tags(name) VALUES ('Gone')").lastrowid
        c.db.execute("INSERT INTO artifact_tags(artifact_id, tag_id, at) VALUES (?,?,?)", (env["ids"]["ravi"][0], t, 1))
        c.db.execute("DELETE FROM tags WHERE id=?", (t,))
        assert c.db.execute("SELECT COUNT(*) FROM artifact_tags WHERE tag_id=?", (t,)).fetchone()[0] == 0
        c.db.commit()
    finally:
        c.close()
    assert api(env, "GET", "/artifact-tags/removed")["total"] >= 1


def test_reprocess_keeps_tagged_artifacts():
    from analyser.ingest.reprocess import _referenced_artifacts
    con = sqlite3.connect(":memory:")
    con.executescript("CREATE TABLE artifact_tags(artifact_id INTEGER, tag_id INTEGER);"
                      "INSERT INTO artifact_tags VALUES (7, 1);")
    assert _referenced_artifacts(con, [7, 8]) == {7}


def test_portable_case_carries_artifact_tags(env, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    # a tag used ONLY on records must travel too
    only = _tag(env, "Records only")
    api(env, "POST", "/artifact-tags/tag", json={"tag_id": only, "artifact_ids": [env["ids"]["ravi"][1]]})
    r = api(env, "POST", "/portable", json={"scope": "all", "name": "Arttags copy", "dest_dir": str(out)})
    end = time.time() + 120
    while True:
        j = api(env, "GET", f"/jobs/{r['job_id']}")
        if j["status"] in ("done", "failed", "cancelled"):
            break
        assert time.time() < end
        time.sleep(0.05)
    assert j["status"] == "done", j
    dst = next(p for p in out.iterdir() if p.name.endswith(".case"))
    con = sqlite3.connect(str(dst / "case.db"))
    try:
        src = sorted(q(env, "SELECT artifact_id, tag_id FROM artifact_tags"))
        got = sorted(con.execute("SELECT artifact_id, tag_id FROM artifact_tags").fetchall())
        assert got == [tuple(x) for x in src] and got
        names = {x[0] for x in con.execute("SELECT name FROM tags")}
        assert "Records only" in names
    finally:
        con.close()
