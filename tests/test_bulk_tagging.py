"""Bulk tagging: preview / apply over a search, family expansion, cap + typed confirmation, exact undo with conflict
detection, tag-from-list (hashes / ids / paths) and exclusive tag groups (analyser/features/bulk_tagging.py)."""
from __future__ import annotations

import os
import sqlite3

import pytest
from fastapi.testclient import TestClient

from analyser import edition
from analyser.api.app import create_app
from analyser.features import bulk_tagging as bt
from test_findings import demo_workspace

H = {"X-Examiner": "SI Bulk"}
H2 = {"X-Examiner": "SI Other"}


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws, cid = demo_workspace(tmp_path_factory)
    os.environ.pop(edition.ENV_VAR, None)
    with TestClient(create_app(ws)) as client:
        yield {"client": client, "c": cid, "path": os.path.join(ws, cid + ".case", "case.db")}


def api(env, method, path, expect=200, headers=H, **kw):
    r = env["client"].request(method, f"/api/cases/{env['c']}{path}", headers=headers, **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text[:800])
    return r.json() if r.headers.get("content-type", "").startswith("application/json") else r


def db(env):
    con = sqlite3.connect(f"file:{env['path']}?mode=ro", uri=True)
    return con


def rows_of(env, tid):
    with db(env) as con:
        return sorted(con.execute("SELECT item_id, note, by_user, at FROM item_tags WHERE tag_id=?", (tid,)).fetchall())


def tag(env, name):
    return api(env, "POST", "/tags", json={"name": name})["id"]


def audits(env, action):
    with db(env) as con:
        import json
        return [json.loads(r[0] or "null") for r in con.execute("SELECT detail FROM audit WHERE action=? ORDER BY id",
                                                                (action,))]


PDF = {"q": "", "filters": {"category": ["PDF"]}}
EMAIL = {"filters": {"category": ["Email"]}}


def test_preview_then_apply_all_results(env):
    tid = tag(env, "Bulk PDFs")
    with db(env) as con:
        pdfs = [r[0] for r in con.execute("SELECT id FROM items WHERE category='PDF' ORDER BY id")]
        fam = {r[0] for r in con.execute("SELECT id FROM items WHERE family_id IN (SELECT family_id FROM items WHERE "
                                         "category='PDF' AND family_id IS NOT NULL)")} | set(pdfs)
    api(env, "POST", "/tag-items", json={"tag_id": tid, "item_ids": pdfs[:3]})     # 3 already tagged
    p = api(env, "POST", "/tag-bulk/preview", json={"tag_id": tid, "op": "add", "search": PDF, "include_family": True})
    assert p["matched"] == len(pdfs) and p["targeted"] == len(fam) and p["family_added"] == len(fam) - len(pdfs)
    assert p["already"] == 3 and p["would_change"] == len(fam) - 3
    assert p["cap"] == bt.BULK_MAX and p["over_cap"] is False and p["confirm_required"] is False
    assert len(rows_of(env, tid)) == 3                                               # preview changed nothing
    r = api(env, "POST", "/tag-bulk/apply", json={"tag_id": tid, "op": "add", "search": PDF, "include_family": True})
    assert r["added"] == len(fam) - 3 and r["batch_id"] and r["targeted"] == len(fam)
    assert {x[0] for x in rows_of(env, tid)} == fam
    a = audits(env, "tag.add")[-1]
    assert a["batch_id"] == r["batch_id"] and a["count"] == r["added"] and a["source"] == "search"
    b = api(env, "GET", f"/tag-batches/{r['batch_id']}")
    assert b["actor"] == "SI Bulk" and b["tag_name"] == "Bulk PDFs" and b["rows"] == {"+": r["added"]}
    assert b["source"]["search"]["filters"] == {"category": ["PDF"]} and b["undoable"] is True
    # untag all results of the search
    u = api(env, "POST", "/tag-bulk/apply", json={"tag_id": tid, "op": "remove", "search": PDF})
    assert u["removed"] == len(pdfs) and audits(env, "tag.remove")[-1]["batch_id"] == u["batch_id"]
    assert {x[0] for x in rows_of(env, tid)} == fam - set(pdfs)


def test_confirmation_and_cap(env, monkeypatch):
    tid = tag(env, "Confirm me")
    monkeypatch.setattr(bt, "CONFIRM_OVER", 5)
    p = api(env, "POST", "/tag-bulk/preview", json={"tag_id": tid, "search": PDF})
    assert p["confirm_required"] is True
    r = api(env, "POST", "/tag-bulk/apply", expect=409, json={"tag_id": tid, "search": PDF})
    assert r["preview"]["targeted"] == p["targeted"]
    api(env, "POST", "/tag-bulk/apply", expect=409, json={"tag_id": tid, "search": PDF, "confirm_count": p["targeted"] - 1})
    assert rows_of(env, tid) == []
    ok = api(env, "POST", "/tag-bulk/apply", json={"tag_id": tid, "search": PDF, "confirm_count": p["targeted"]})
    assert ok["added"] == p["targeted"]
    monkeypatch.setattr(bt, "BULK_MAX", 3)
    assert api(env, "POST", "/tag-bulk/preview", json={"tag_id": tid, "search": PDF})["over_cap"] is True
    r = api(env, "POST", "/tag-bulk/apply", expect=400, json={"tag_id": tid, "op": "remove", "search": PDF,
                                                               "confirm_count": p["targeted"]})
    assert "limited to 3" in r["detail"]
    assert len(rows_of(env, tid)) == p["targeted"]                                   # nothing removed
    api(env, "POST", "/tag-bulk/apply", expect=400, json={"tag_id": tid})            # no target
    api(env, "POST", "/tag-bulk/apply", expect=404, json={"tag_id": 99999, "item_ids": [1]})
    api(env, "POST", "/tag-bulk/apply", expect=400, json={"tag_id": tid, "op": "flip", "item_ids": [1]})


def test_undo_restores_exact_prior_state(env):
    tid = tag(env, "Undo exact")
    with db(env) as con:
        pdfs = [r[0] for r in con.execute("SELECT id FROM items WHERE category='PDF' ORDER BY id")]
    api(env, "POST", "/tag-items", headers=H2, json={"tag_id": tid, "item_ids": pdfs[:4], "note": "first look"})
    before = rows_of(env, tid)
    # untag all -> undo must bring back the same rows (note, examiner, time) - not new rows
    u = api(env, "POST", "/tag-bulk/apply", json={"tag_id": tid, "op": "remove", "search": PDF})
    assert u["removed"] == 4 and rows_of(env, tid) == []
    dry = api(env, "POST", f"/tag-batches/{u['batch_id']}/undo", json={"dry_run": True})
    assert dry["dry_run"] and dry["check"]["conflicts"] == 0 and rows_of(env, tid) == []
    res = api(env, "POST", f"/tag-batches/{u['batch_id']}/undo")
    assert rows_of(env, tid) == before
    assert res["batch"]["op"] == "undo" and res["batch"]["undo_of"] == u["batch_id"] and res["batch"]["added"] == 4
    a = audits(env, "tag.undo")[-1]
    assert a["undo_of"] == u["batch_id"] and a["restored"] == 4 and sorted(a["items_restored"]) == pdfs[:4]
    hist = api(env, "GET", "/tag-batches?limit=5")["batches"]
    assert hist[0]["op"] == "undo" and hist[1]["id"] == u["batch_id"] and hist[1]["undone_by"] == "SI Bulk"
    assert hist[1]["undoable"] is False and hist[0]["undoable"] is False
    api(env, "POST", f"/tag-batches/{u['batch_id']}/undo", expect=409)              # already undone
    api(env, "POST", f"/tag-batches/{res['batch']['id']}/undo", expect=409)         # an undo is not undoable
    # tag with a note over already-tagged rows -> undo puts the old notes back and removes only the new rows
    r = api(env, "POST", "/tag-items", json={"tag_id": tid, "item_ids": pdfs[:6], "note": "second look"})
    assert r["tagged"] == 2
    assert {x[1] for x in rows_of(env, tid)} == {"second look"}
    api(env, "POST", f"/tag-batches/{r['batch_id']}/undo")
    assert rows_of(env, tid) == before


def test_undo_refused_when_rows_changed_since(env):
    tid = tag(env, "Undo conflict")
    with db(env) as con:
        pdfs = [r[0] for r in con.execute("SELECT id FROM items WHERE category='PDF' ORDER BY id")]
    r = api(env, "POST", "/tag-bulk/apply", json={"tag_id": tid, "search": PDF})
    api(env, "POST", "/untag-items", json={"tag_id": tid, "item_ids": pdfs[:2]})     # changed afterwards
    api(env, "POST", "/tag-items", headers=H2, json={"tag_id": tid, "item_ids": pdfs[:1]})   # re-added by someone else
    snap = rows_of(env, tid)
    e = api(env, "POST", f"/tag-batches/{r['batch_id']}/undo", expect=409)
    assert e["check"]["conflicts"] == 2 and "2 of the" in e["detail"]
    assert rows_of(env, tid) == snap                                                  # nothing changed
    assert api(env, "GET", f"/tag-batches/{r['batch_id']}")["check"]["conflicts"] == 2
    # the later batches are still undoable in reverse order, and then the original batch is too
    hist = [b for b in api(env, "GET", f"/tag-batches?tag_id={tid}")["batches"]]
    for b in hist[:2]:
        api(env, "POST", f"/tag-batches/{b['id']}/undo")
    api(env, "POST", f"/tag-batches/{r['batch_id']}/undo")
    assert rows_of(env, tid) == []
    # deleting the tag makes its batches non-undoable
    r2 = api(env, "POST", "/tag-items", json={"tag_id": tid, "item_ids": pdfs[:2]})
    api(env, "DELETE", f"/tags/{tid}")
    assert "deleted" in api(env, "POST", f"/tag-batches/{r2['batch_id']}/undo", expect=409)["detail"]


def test_exclusive_groups(env):
    rel, nrel, priv, hot = (tag(env, n) for n in ("Relevant X", "Not relevant X", "Privileged X", "Hot X"))
    assert all(t["group_id"] is None for t in api(env, "GET", "/tags"))              # existing tags: no group
    with db(env) as con:
        pdfs = [r[0] for r in con.execute("SELECT id FROM items WHERE category='PDF' ORDER BY id")]
    # items carrying two tags before the group becomes exclusive are reported, not changed
    api(env, "POST", "/tag-items", json={"tag_id": rel, "item_ids": pdfs[:5], "note": "r"})
    api(env, "POST", "/tag-items", json={"tag_id": priv, "item_ids": pdfs[4:6]})
    g = api(env, "POST", "/tag-groups", json={"name": "Relevance X", "exclusive": False, "tag_ids": [rel, nrel, priv]})
    assert set(g["tag_ids"]) == {rel, nrel, priv} and g["exclusive"] is False
    api(env, "POST", "/tag-groups", expect=409, json={"name": "relevance x"})
    # non-exclusive: no removal
    p = api(env, "POST", "/tag-bulk/preview", json={"tag_id": nrel, "item_ids": pdfs[:2]})
    assert p["excl_removals"] == [] and p["group"]["exclusive"] is False
    g = api(env, "PUT", f"/tag-groups/{g['id']}", json={"exclusive": True})
    assert g["exclusive"] is True and g["conflicts"] == 1                            # pdfs[4] has Relevant + Privileged
    assert len(rows_of(env, rel)) == 5 and len(rows_of(env, priv)) == 2
    assert {t["id"]: t["group_id"] for t in api(env, "GET", "/tags")}[rel] == g["id"]
    # exclusive: applying Not relevant removes Relevant / Privileged from those items (and only those)
    p = api(env, "POST", "/tag-bulk/preview", json={"tag_id": nrel, "item_ids": pdfs[3:6]})
    assert {x["name"]: x["items"] for x in p["excl_removals"]} == {"Relevant X": 2, "Privileged X": 2}
    assert p["excl_items"] == 3 and p["would_change"] == 3
    before_rel, before_priv = rows_of(env, rel), rows_of(env, priv)
    r = api(env, "POST", "/tag-items", json={"tag_id": nrel, "item_ids": pdfs[3:6]})
    assert r["tagged"] == 3 and r["exclusive_removed"] == {"Relevant X": 2, "Privileged X": 2}
    assert [x[0] for x in rows_of(env, rel)] == pdfs[:3] and rows_of(env, priv) == []
    assert audits(env, "tag.add")[-1]["exclusive_removed"] == {"Relevant X": 2, "Privileged X": 2}
    # a tag outside the group is untouched
    api(env, "POST", "/tag-items", json={"tag_id": hot, "item_ids": pdfs[:3]})
    api(env, "POST", "/tag-items", json={"tag_id": rel, "item_ids": pdfs[:3]})
    assert len(rows_of(env, hot)) == 3
    # undo restores the removed group tags exactly
    api(env, "POST", f"/tag-batches/{r['batch_id']}/undo")
    assert rows_of(env, rel) == before_rel and rows_of(env, priv) == before_priv and rows_of(env, nrel) == []
    # membership changes and deletion; tags survive the group
    api(env, "PUT", f"/tags/{priv}/group", json={"group_id": None})
    gs = {x["id"]: x for x in api(env, "GET", "/tag-groups")}
    assert priv not in gs[g["id"]]["tag_ids"]
    api(env, "DELETE", f"/tag-groups/{g['id']}")
    assert all(t["group_id"] is None for t in api(env, "GET", "/tags"))
    assert len(rows_of(env, rel)) == 5
    acts = [a for a in ("tag.group.create", "tag.group.update", "tag.group.member", "tag.group.delete") if audits(env, a)]
    assert len(acts) == 4


def test_tag_from_list(env):
    with db(env) as con:
        r = con.execute("SELECT id, vpath, md5, sha1, sha256 FROM items WHERE md5 IS NOT NULL AND sha256 IS NOT NULL "
                        "AND category='PDF' ORDER BY id LIMIT 6").fetchall()
        ev = dict(con.execute("SELECT id, label FROM evidence"))
        dup = con.execute("SELECT sha256, COUNT(*) FROM items WHERE sha256 IS NOT NULL GROUP BY sha256 "
                          "HAVING COUNT(*) > 1 LIMIT 1").fetchone()
    eid = int(r[4][1].split(":")[0][2:])
    lines = [
        "# exhibit list",
        f"{r[0][2].upper()}  {r[0][1]}",                                   # md5sum style, upper case
        f"{r[1][3]},whatever.pdf",                                          # sha1 in a CSV line
        r[2][4],                                                            # sha256
        str(r[3][0]),                                                       # item id
        r[4][1].split(":", 1)[1].upper().replace("/", "\\"),                # path w/o prefix, case + backslashes
        f"{ev[eid]}:{r[5][1].split(':', 1)[1]}",                            # evidence label as prefix
        r[5][1],                                                            # duplicate of the previous (same item)
        "d41d8cd98f00b204e9800998ecf8427f",                                 # md5 not in case
        "/no/such/file.txt",
        "=cmd|' /C calc'!A0",                                               # formula injection in CSV
    ]
    if dup:
        lines.append(dup[0])
    text = "\n".join(lines)
    s = api(env, "POST", "/tag-bulk/resolve-list", json={"text": text})
    assert s["kinds"]["md5"] == 2 and s["kinds"]["sha1"] == 1 and s["kinds"]["id"] == 1
    assert s["unmatched_entries"] == 3 and {u["value"] for u in s["unmatched"]} >= {"/no/such/file.txt"}
    want = {x[0] for x in r}
    if dup:
        assert any(m["items"] == dup[1] for m in s["matched"])
    assert want <= set().union(*[set(m["item_ids"]) for m in s["matched"]])
    csv = api(env, "POST", "/tag-bulk/resolve-list.csv", json={"text": text})
    body = csv.text
    assert body.startswith("\ufeffvalue,kind,reason") and "/no/such/file.txt,path,no item with this path" in body
    assert "d41d8cd98f00b204e9800998ecf8427f,md5,no item with this MD5" in body and "'=cmd" in body
    # explicit kind: lines that are not of that kind are reported, not guessed
    s2 = api(env, "POST", "/tag-bulk/resolve-list", json={"text": f"{r[0][2]}\nnot-a-hash", "kind": "md5"})
    assert s2["matched_entries"] == 1 and s2["unmatched"][0]["reason"].startswith("not a valid MD5")
    api(env, "POST", "/tag-bulk/resolve-list", expect=400, json={"text": " "})
    api(env, "POST", "/tag-bulk/resolve-list", expect=400, json={"text": "x", "kind": "crc"})
    # apply from the list (server resolves it again)
    tid = tag(env, "From list")
    p = api(env, "POST", "/tag-bulk/preview", json={"tag_id": tid, "list": {"text": text}})
    assert p["targeted"] == s["items"] and p["list"]["unmatched_entries"] == 3
    a = api(env, "POST", "/tag-bulk/apply", json={"tag_id": tid, "list": {"text": text}})
    assert a["added"] == s["items"] and {x[0] for x in rows_of(env, tid)} >= want
    assert api(env, "GET", f"/tag-batches/{a['batch_id']}")["source"]["list"]["unmatched_entries"] == 3


def test_parse_list_unit():
    e = bt.parse_list("A" * 32 + "\n" + "a" * 32 + "\n#12\n12\n\n# comment\n'C:\\x\\y.txt'\n")
    assert [x["kind"] for x in e] == ["md5", "id", "path"] and e[2]["key"] == "C:\\x\\y.txt"


def test_read_only_and_reader_rules(monkeypatch):
    for p in ("/tag-bulk/apply", "/tag-bulk/preview", "/tag-batches/3/undo", "/tag-groups", "/tags/2/group",
              "/tag-bulk/resolve-list"):
        assert edition.refusal("POST", f"/api/cases/x{p}", lambda c: True) == edition.READ_ONLY_MESSAGE
        assert edition.refusal("POST", f"/api/cases/x{p}", lambda c: False) is None
    monkeypatch.setenv(edition.ENV_VAR, "reader")
    assert edition.refusal("POST", "/api/cases/x/tag-bulk/apply", lambda c: False) is None   # reader may annotate
    assert edition.refusal("GET", "/api/cases/x/tag-batches", lambda c: True) is None


def test_tag_delete_reports_record_tags(env):
    tid = tag(env, "Delete counts")
    with db(env) as con:
        pdf = con.execute("SELECT id FROM items WHERE category='PDF' LIMIT 1").fetchone()[0]
        art = con.execute("SELECT id FROM artifacts LIMIT 1").fetchone()[0]
    api(env, "POST", "/tag-items", json={"tag_id": tid, "item_ids": [pdf]})
    w = sqlite3.connect(env["path"])
    w.execute("INSERT INTO artifact_tags(artifact_id, tag_id, note, by_user, at) VALUES (?,?,NULL,'x',1)", (art, tid))
    w.commit()
    w.close()
    t = next(x for x in api(env, "GET", "/tags") if x["id"] == tid)
    assert t["count"] == 1 and t["records"] == 1
    api(env, "DELETE", f"/tags/{tid}")
    assert audits(env, "tag.delete")[-1] == {"items": 1, "records": 1}
