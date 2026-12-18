"""Key evidence (star) - analyser/features/key_evidence.py: API, snapshots, ranking, exports (ZIP package, Word /
PDF / HTML document, Excel), report annex, read-only and reader-edition rules. Synthetic case built directly in
SQLite (no ingest)."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import sqlite3
import zipfile

import pytest
from fastapi.testclient import TestClient

from analyser import edition
from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import key_evidence as KE

H = {"X-Examiner": "Examiner One"}
T0 = 1709280000.0          # 2024-03-01 08:00 UTC
GEN = 1767225600.0         # fixed generation time for determinism checks
NATIVES = {10: b"From: a@example.org\r\nSubject: invoice\r\n\r\nSynthetic invoice e-mail.\r\n",
           11: b"%PDF-1.4 synthetic attachment\n",
           13: b"SQLite format 3\x00 synthetic chat database"}


def _jpeg(color) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (32, 24), color).save(buf, "JPEG", quality=80)
    return buf.getvalue()


def _build(ws, name="Key Evidence Case") -> str:
    c = Case.create(str(ws), name, examiner="DC Test")
    db = c.db
    db.execute("INSERT INTO custodians(id, name) VALUES (1, 'Asha Rao')")
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status, custodian_id) VALUES "
               "(1, 'Laptop', '/nonexistent', 1, 'done', 1)")
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (2, 'Phone', '/nonexistent', 1, "
               "'done')")
    pic = _jpeg((200, 30, 30))
    thumb = _jpeg((10, 120, 200))
    blobs = dict(NATIVES)
    blobs[12] = pic
    rows = [  # id, ev, name, category, family, custodian, doc_time
        (10, 1, "invoice.eml", "Email", 10, 1, T0),
        (11, 1, "invoice.pdf", "Documents", 10, 1, T0),
        (12, 1, "photo.jpg", "Pictures", None, 1, T0 + 86400),
        (13, 2, "msgstore.db", "Databases", None, None, None),
        (14, 1, "notes.txt", "Documents", None, 1, T0 + 2 * 86400),
    ]
    for iid, ev, nm, cat, fam, cust, dtm in rows:
        data = blobs.get(iid, b"plain synthetic notes")
        sha = hashlib.sha256(data).hexdigest()
        c.cas.put_bytes(data, sha)
        vpath = f"ev{ev}:/{nm}" if iid != 11 else "ev1:/invoice.eml!/invoice.pdf"
        db.execute("INSERT INTO items(id, evidence_id, parent_id, family_id, custodian_id, vpath, name, ext, size, "
                   "category, mtime, doc_time, md5, sha256, stored, thumb_sha256, archive_depth) "
                   "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)",
                   (iid, ev, 10 if iid == 11 else None, fam, cust, vpath, nm, nm.rsplit(".", 1)[-1], len(data), cat,
                    T0 - 3600, dtm, hashlib.md5(data).hexdigest(), sha, None, 1 if iid == 11 else 0))
        db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)",
                   (iid, nm, "invoice payment" if iid in (10, 11) else "other text", ""))
    tsha = hashlib.sha256(thumb).hexdigest()
    c.cas.put_bytes(thumb, tsha)
    db.execute("UPDATE items SET thumb_sha256=? WHERE id=12", (tsha,))
    for i in range(4):
        d = {"chat": "Ravi", "sender": "Ravi Mehta" if i % 2 else "Sam Okoro", "recipient": "Group Ravi",
             "text": f"message {i} cash ready", "app": "WhatsApp"}
        db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES "
                   "(?, 13, 'chat.message', 'Chat', ?, ?, ?, ?)",
                   (100 + i, T0 + i * 60, f"{d['sender']}: {d['text']}", json.dumps(d), f"table=messages;rowid={i}"))
    db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES "
               "(200, 13, 'call.log', 'Calls', ?, 'Call +447009000001', ?, 'table=calls;rowid=1')",
               (T0 + 7200, json.dumps({"number": "+447009000001", "direction": "out", "duration": 31})))
    db.commit()
    path = c.path
    c.close()
    return path


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws = tmp_path_factory.mktemp("ke_ws")
    path = _build(ws)
    cid = os.path.basename(path)[: -len(".case")]
    with TestClient(create_app(str(ws))) as client:
        yield {"client": client, "c": cid, "path": path, "ws": str(ws)}


def api(env, method, path, expect=200, case=None, **kw):
    kw.setdefault("headers", H)
    r = env["client"].request(method, f"/api/cases/{case or env['c']}{path}", **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text[:800])
    return r.json()


def q(env, sql, *p):
    con = sqlite3.connect(os.path.join(env["path"], "case.db"))
    try:
        return con.execute(sql, p).fetchall()
    finally:
        con.close()


def audits(env, action):
    env["client"].app.state.ca.audit_flush()
    return [(r[0], json.loads(r[1]) if r[1] else None) for r in
            q(env, "SELECT target, detail FROM audit WHERE action=? ORDER BY id", action)]


def ranks(env):
    return [(r["kind"], r["target_id"]) for r in api(env, "GET", "/key-evidence")["items"]]


# ---------------------------------------------------------------------------------------------- tests
def test_star_status_list_and_snapshot(env):
    r = api(env, "POST", "/key-evidence", json={"targets": [{"kind": "item", "id": 12}, {"kind": "artifact", "id": 101}],
                                                 "note": "Photo of the cash"})
    assert r == {"added": 2, "already": 0}
    r = api(env, "POST", "/key-evidence", json={"targets": [{"kind": "item", "id": 12}]})
    assert r == {"added": 0, "already": 1}
    st = api(env, "GET", "/key-evidence/status?items=12,13&artifacts=101,102")
    assert st == {"items": {"12": True, "13": False}, "artifacts": {"101": True, "102": False}}
    lst = api(env, "GET", "/key-evidence")
    assert lst["total"] == 2 and [e["rank"] for e in lst["items"]] == [1, 2]
    pic, msg = lst["items"]
    s = pic["snapshot"]
    assert s["vpath"] == "ev1:/photo.jpg" and s["sha256"] == hashlib.sha256(_jpeg((200, 30, 30))).hexdigest()
    assert s["md5"] and s["custodian"] == "Asha Rao" and s["evidence_id"] == 1 and s["doc_time"] == "2024-03-02T08:00:00Z"
    assert pic["by_user"] == "Examiner One" and pic["note"] == "Photo of the cash"
    assert pic["current"] == {"exists": True, "sha256_matches": True, "sha256": s["sha256"]}
    m = msg["snapshot"]
    assert msg["item_id"] == 13 and m["artifact_type"] == "chat.message" and m["locator"] == "table=messages;rowid=1"
    assert m["artifact_ts"] == "2024-03-01T08:01:00Z" and m["data"]["text"] == "message 1 cash ready"
    assert m["vpath"] == "ev2:/msgstore.db" and m["sha256"] == hashlib.sha256(NATIVES[13]).hexdigest()
    a = audits(env, "key_evidence.add")
    assert a and a[0][1]["count"] == 2 and a[0][1]["targets"][0]["sha256"] == s["sha256"]
    assert api(env, "GET", f"/key-evidence/{pic['id']}")["id"] == pic["id"]
    # facets
    f = lst["facets"]
    assert f["kind"] == {"item": 1, "artifact": 1}
    assert {t["value"] for t in f["type"]} == {"Pictures", "chat.message"}


def test_bad_requests(env):
    api(env, "POST", "/key-evidence", expect=400, json={"targets": []})
    api(env, "POST", "/key-evidence", expect=400, json={"targets": [{"kind": "entity", "id": 1}]})
    api(env, "POST", "/key-evidence", expect=400, json={"targets": [{"kind": "item", "id": "x"}]})
    api(env, "POST", "/key-evidence", expect=404, json={"targets": [{"kind": "item", "id": 9999}]})
    api(env, "POST", "/key-evidence", expect=404, json={"targets": [{"kind": "artifact", "id": 9999}]})
    api(env, "PUT", "/key-evidence/9999", expect=404, json={"note": "x"})
    api(env, "GET", "/key-evidence?sort=nope", expect=400)
    api(env, "POST", "/key-evidence/search", expect=400, json={})
    api(env, "POST", "/key-evidence/export", expect=400, json={"format": "rtf"})
    api(env, "POST", "/key-evidence/export", expect=400, json={"format": "pdf", "timezone": "Mars/Base"})


def test_star_all_search_results_with_family(env):
    r = api(env, "POST", "/key-evidence/search", json={"search": {"q": "invoice"}})
    assert r["matched"] == 2 and r["added"] == 2          # e-mail + attachment
    api(env, "POST", "/key-evidence/remove", json={"targets": [{"kind": "item", "id": 11}]})
    r = api(env, "POST", "/key-evidence/search", json={"search": {"q": "\"invoice.eml\""}, "include_family": True})
    assert r["added"] == 1 and r["already"] == 1         # family brought the attachment back
    a = audits(env, "key_evidence.add")[-1][1]
    assert a["source"]["kind"] == "search" and a["include_family"] is True and a["family_added"] == 1
    st = api(env, "GET", "/key-evidence/status?items=10,11,14")["items"]
    assert st == {"10": True, "11": True, "14": False}
    r = api(env, "POST", "/key-evidence", json={"targets": [{"kind": "item", "id": 14}], "include_family": True})
    assert r == {"added": 1, "already": 0}


def test_rank_note_reorder_and_remove(env):
    before = ranks(env)
    assert len(before) == 5
    ids = {(e["kind"], e["target_id"]): e["id"] for e in api(env, "GET", "/key-evidence")["items"]}
    e = api(env, "PUT", f"/key-evidence/{ids[('item', 14)]}", json={"rank": 1, "note": "Ledger notes"})
    assert e["rank"] == 1 and e["note"] == "Ledger notes"
    assert ranks(env) == [("item", 14)] + before[:4]
    u = audits(env, "key_evidence.update")[-1][1]
    assert u["rank_before"] == 5 and u["rank"] == 1 and u["note"] == "Ledger notes"
    api(env, "POST", "/key-evidence/reorder", json={"ids": [ids[("artifact", 101)], ids[("item", 12)]]})
    order = ranks(env)
    assert order[:2] == [("artifact", 101), ("item", 12)] and len(order) == 5
    assert [x["rank"] for x in api(env, "GET", "/key-evidence")["items"]] == [1, 2, 3, 4, 5]
    # filters
    assert api(env, "GET", "/key-evidence?kind=artifact")["total"] == 1
    assert api(env, "GET", "/key-evidence?type=Documents")["total"] == 2
    assert api(env, "GET", "/key-evidence?custodian=Asha%20Rao")["total"] == 4
    assert api(env, "GET", "/key-evidence?evidence_id=2")["total"] == 1
    assert api(env, "GET", "/key-evidence?date_from=2024-03-02&date_to=2024-03-02")["total"] == 1
    assert api(env, "GET", "/key-evidence?q=ledger")["total"] == 1
    assert [x["target_id"] for x in api(env, "GET", "/key-evidence?sort=doc_time&kind=item")["items"]][:2] == [10, 11]
    # remove + renumber
    api(env, "POST", "/key-evidence/remove", json={"targets": [{"kind": "item", "id": 12}]})
    lst = api(env, "GET", "/key-evidence")["items"]
    assert [x["rank"] for x in lst] == [1, 2, 3, 4] and ("item", 12) not in ranks(env)
    rm = audits(env, "key_evidence.remove")[-1][1]
    assert rm["removed"][0]["target_id"] == 12 and rm["removed"][0]["sha256"]
    api(env, "POST", "/key-evidence", json={"targets": [{"kind": "item", "id": 12}], "note": "Photo of the cash"})
    assert ranks(env)[-1] == ("item", 12)


def test_snapshot_detects_changes(env, tmp_path):
    path = _build(tmp_path, "Snapshot copy")
    c = Case(path)
    try:
        r = KE.add(c, [("item", 14), ("artifact", 102), ("item", 12)], "tester")
        assert r["added"] == 3
        c.db.execute("UPDATE items SET sha256='0'||substr(sha256, 2) WHERE id=14")   # content changed on re-processing
        c.db.execute("DELETE FROM artifacts WHERE id=102")                              # record removed
        c.db.commit()
        cur = {(e["kind"], e["target_id"]): e["current"] for e in KE.list_entries(c.db)["items"]}
        assert cur[("item", 14)]["exists"] and cur[("item", 14)]["sha256_matches"] is False
        assert cur[("artifact", 102)] ["exists"] is False and cur[("artifact", 102)]["sha256_matches"] is None
        assert cur[("item", 12)]["sha256_matches"] is True
        # a different record reusing the id is not the starred one
        c.db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES "
                     "(102, 13, 'chat.message', 'Chat', 1, 'other', '{}', 'table=messages;rowid=999')")
        cur = {(e["kind"], e["target_id"]): e["current"] for e in KE.list_entries(c.db)["items"]}
        assert cur[("artifact", 102)]["exists"] is False
        # the snapshot itself is unchanged
        e = next(x for x in KE.list_entries(c.db)["items"] if x["target_id"] == 102)
        assert e["snapshot"]["data"]["text"] == "message 2 cash ready"
    finally:
        c.close()


def _zip_entries(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def test_zip_package_contents_and_determinism(env):
    c = Case(env["path"], readonly=True)
    try:
        info, data = KE.build_export(c, {"format": "zip", "timezone": "Asia/Kolkata"}, "Examiner One", GEN)
        info2, data2 = KE.build_export(c, {"format": "zip", "timezone": "Asia/Kolkata"}, "Examiner One", GEN)
        assert data == data2, "package must be byte-identical for the same case state and generation time"
        rows = KE.export_rows(c.db)
    finally:
        c.close()
    z = _zip_entries(data)
    first = rows[0]
    assert first["kind"] == "artifact"
    f1 = next(n for n in z if n.startswith("001_"))
    assert f1.startswith("001_") and {n.split("/", 1)[1] for n in z if n.startswith(f1.split("/")[0] + "/")} == \
        {"record.txt", "record.json"}
    assert "message 1 cash ready" in z[f1.split("/")[0] + "/record.txt"].decode()
    # natives: the photo, the e-mail; the chat database once under _sources even if several records come from it
    pic = next(n for n in z if n.endswith("/photo.jpg"))
    assert hashlib.sha256(z[pic]).hexdigest() == hashlib.sha256(_jpeg((200, 30, 30))).hexdigest()
    srcs = [n for n in z if n.startswith("_sources/")]
    assert srcs == ["_sources/item-13_msgstore.db"] and z[srcs[0]] == NATIVES[13]
    man = json.loads(z["manifest.json"])
    assert man["time_zone"] == "Asia/Kolkata" and man["generated_at_utc"] == "2026-01-01T00:00:00Z"
    for name, meta in man["files"].items():
        assert hashlib.sha256(z[name]).hexdigest() == meta["sha256"]
        assert hashlib.md5(z[name]).hexdigest() == meta["md5"]
    assert [e["rank"] for e in man["entries"]] == list(range(1, len(rows) + 1))
    rd = list(csv.DictReader(io.StringIO(z["manifest.csv"].decode("utf-8-sig"))))
    assert {r["file"] for r in rd} >= {pic, srcs[0]}
    prow = next(r for r in rd if r["file"] == pic)
    assert prow["original_vpath"] == "ev1:/photo.jpg" and prow["custodian"] == "Asha Rao"
    assert prow["note"] == "Photo of the cash" and prow["starred_by"] == "Examiner One"
    assert prow["sha256"] == prow["recorded_sha256"] and prow["status"].startswith("present; SHA-256 matches")
    assert "key-evidence-report.html" in z and "README.txt" in z
    # without natives
    c = Case(env["path"], readonly=True)
    try:
        _, d3 = KE.build_export(c, {"format": "zip", "include_natives": False}, "Examiner One", GEN)
    finally:
        c.close()
    z3 = _zip_entries(d3)
    assert not any(n.startswith("_sources/") or n.endswith("/photo.jpg") for n in z3)
    assert any(n.endswith("/NATIVE_NOT_INCLUDED.txt") for n in z3)


def test_export_endpoint_audits_package_hash(env):
    r = api(env, "POST", "/key-evidence/export", json={"format": "zip"})
    f = os.path.join(env["path"], "exports", r["file"])
    with open(f, "rb") as fh:
        assert hashlib.sha256(fh.read()).hexdigest() == r["sha256"]
    a = audits(env, "key_evidence.export")
    assert a and a[-1][0] == r["file"] and a[-1][1]["sha256"] == r["sha256"] and a[-1][1]["format"] == "zip"
    dl = env["client"].get(r["url"], headers=H)
    assert dl.status_code == 200 and hashlib.sha256(dl.content).hexdigest() == r["sha256"]
    # a subset by ids
    ids = [e["id"] for e in api(env, "GET", "/key-evidence?kind=artifact")["items"]]
    r2 = api(env, "POST", "/key-evidence/export", json={"format": "html", "ids": ids})
    assert r2["entries"] == 1
    api(env, "POST", "/key-evidence/export", expect=404, json={"format": "html", "ids": [99999]})


def test_report_document_formats(env):
    from analyser.features.report_render import render
    c = Case(env["path"], readonly=True)
    try:
        rows = KE.export_rows(c.db)
        m = KE.report_model(c, rows, GEN, "Examiner One", "Asia/Kolkata")
        m2 = KE.report_model(c, rows, GEN, "Examiner One", "Asia/Kolkata")
        html = render(m, "html")
        assert html == render(m2, "html")
        t = html.decode("utf-8")
        assert "KE-001" in t and "message 1 cash ready" in t and "Ravi Mehta" in t and "Group Ravi" in t
        assert "UTC+05:30" in t                        # times with the zone
        assert "PLACEHOLDER" in t                      # certificate text is the user's; placeholder until entered
        ent = next(s for s in m["sections"] if s["anchor"] == "sec-ke-entries")
        assert any(b["t"] == "image" for b in ent["blocks"])          # picture thumbnail
        assert any(b["t"] == "chat" for b in ent["blocks"])           # chat record
        assert any(b["t"] == "comment" and b["text"] == "Photo of the cash" for b in ent["blocks"])
        for fmt, magic in (("pdf", b"%PDF"), ("docx", b"PK")):
            out = render(m, fmt)
            assert out[:len(magic)] == magic and len(out) > 2000
        fi = next(s for s in m["sections"] if s["anchor"] == "sec-file-index")
        assert {r[0] for b in fi["blocks"] if b["t"] == "table" for r in b["rows"]} >= {"12", "13"}
    finally:
        c.close()


def test_xlsx_export(env, tmp_path):
    import openpyxl
    c = Case(env["path"], readonly=True)
    try:
        rows = KE.export_rows(c.db)
        data = KE.build_xlsx(c, rows, GEN, "Examiner One", "UTC")
    finally:
        c.close()
    p = tmp_path / "ke.xlsx"
    p.write_bytes(data)
    wb = openpyxl.load_workbook(str(p), read_only=True)
    ws = wb["Key evidence"] if "Key evidence" in wb.sheetnames else wb[[n for n in wb.sheetnames if "Key" in n][0]]
    got = list(ws.iter_rows(values_only=True))
    assert got[0][0] == "Rank" and len(got) == len(rows) + 1
    assert [r[0] for r in got[1:]] == list(range(1, len(rows) + 1))
    assert any(r[14] == "message 1 cash ready" for r in got[1:])
    # also reachable through the generic Excel export
    from analyser.features.xlsx_export import normalise
    assert normalise({"kind": "key_evidence"})["kind"] == "key_evidence"


def test_main_report_annex(env):
    from analyser.features.report_render import build_model, normalise_settings, render
    c = Case(env["path"], readonly=True)
    try:
        st = normalise_settings({"include": {"key_evidence": True, "findings": False}, "formats": ["html"]})
        m = build_model(c, st, 1, GEN)
        sec = next(s for s in m["sections"] if s["anchor"] == "sec-key-evidence")
        assert sec["heading"].endswith("Key evidence")
        assert any(b["t"] == "table" for b in sec["blocks"])
        assert render(build_model(c, st, 1, GEN), "html") == render(m, "html")
        assert not any(s["anchor"] == "sec-key-evidence" for s in build_model(
            c, normalise_settings({"include": {"findings": False}}), 1, GEN)["sections"])
    finally:
        c.close()


def test_promote_to_finding_uses_findings_api(env):
    e = api(env, "GET", "/key-evidence?kind=artifact")["items"][0]
    f = api(env, "POST", "/findings", json={"target": {"kind": "artifact", "artifact_id": e["target_id"]},
                                             "significance": "key", "comment": e["note"] or ""})
    assert f["artifact_id"] == e["target_id"] and f["significance"] == "key"


def test_read_only_and_reader_edition(env, monkeypatch, tmp_path):
    # reader edition may star (READER_CAN_ANNOTATE), like item tags
    monkeypatch.setenv(edition.ENV_VAR, "reader")
    api(env, "POST", "/key-evidence", json={"targets": [{"kind": "artifact", "id": 103}]})
    monkeypatch.setattr(edition, "READER_CAN_ANNOTATE", False)
    for p, body in (("/key-evidence", {"targets": [{"kind": "artifact", "id": 100}]}),
                    ("/key-evidence/remove", {"targets": [{"kind": "artifact", "id": 103}]}),
                    ("/key-evidence/search", {"search": {"q": "invoice"}}),
                    ("/key-evidence/reorder", {"ids": [1]})):
        assert api(env, "POST", p, expect=403, json=body)["detail"] == edition.READER_STRICT_MESSAGE
    api(env, "POST", "/key-evidence/export", json={"format": "html"})          # export still allowed
    monkeypatch.delenv(edition.ENV_VAR)
    monkeypatch.setattr(edition, "READER_CAN_ANNOTATE", True)
    # read-only case: mutations blocked, reads and export allowed
    path = _build(env["ws"], "Read only copy")
    c = Case(path)
    KE.add(c, [("item", 12), ("artifact", 100)], "tester", "starred before sealing")
    c.db.commit()
    c.close()
    w = sqlite3.connect(os.path.join(path, "case.db"))
    w.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES ('read_only', '1')")
    w.commit()
    w.close()
    ro = os.path.basename(path)[: -len(".case")]
    for m, p, body in (("POST", "/key-evidence", {"targets": [{"kind": "item", "id": 10}]}),
                       ("POST", "/key-evidence/remove", {"ids": [1]}),
                       ("POST", "/key-evidence/search", {"search": {"q": "invoice"}}),
                       ("POST", "/key-evidence/reorder", {"ids": [1]}),
                       ("PUT", "/key-evidence/1", {"note": "x"})):
        assert "read-only" in api(env, m, p, expect=403, case=ro, json=body)["detail"]
    lst = api(env, "GET", "/key-evidence", case=ro)
    assert lst["total"] == 2
    assert api(env, "GET", "/key-evidence/status?items=12", case=ro)["items"] == {"12": True}
    r = api(env, "POST", "/key-evidence/export", case=ro, json={"format": "zip"})
    assert os.path.isfile(os.path.join(path, "exports", r["file"]))
    con = sqlite3.connect(os.path.join(path, "case.db"))
    assert con.execute("SELECT COUNT(*) FROM key_evidence").fetchone()[0] == 2
    con.close()
    assert edition._ALLOWED_RE.match("/key-evidence/export")
    for p in ("/key-evidence", "/key-evidence/remove", "/key-evidence/search", "/key-evidence/1", "/key-evidence/reorder"):
        assert not edition._ALLOWED_RE.match(p)
