"""Hash sets (docs/FEATURES_B1.md §3): library importers, matching, search/summary/insight integration,
API, ingest-finalise hook (real demo-data ingest in a subprocess) and matching performance."""
from __future__ import annotations

import hashlib
import json
import os
import random
import sqlite3
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import hashlib_store as L
from analyser.features import hashsets as HS

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
T0 = 1710000000.0


def hs(b: bytes) -> tuple[str, str, str]:
    return hashlib.md5(b).hexdigest(), hashlib.sha1(b).hexdigest(), hashlib.sha256(b).hexdigest()


def file_sha(p) -> str:
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


@pytest.fixture
def datadir(tmp_path, monkeypatch):
    d = tmp_path / "appdata"
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(d))
    return d


A, B, C, D = b"alpha content", b"bravo content", b"charlie content", b"delta content"


# ============================================================================ importers
def make_fixtures(d) -> dict:
    """{name: (path, expected format, expected entries, check(entries))}"""
    d.mkdir(parents=True, exist_ok=True)
    out = {}
    (d / "plain.txt").write_text(
        f"# exported by tool X\n{hs(A)[0].upper()}\n{hs(B)[1]}  bravo.txt\n{hs(C)[2]} *charlie.bin\n"
        f"not-a-hash\n{hs(A)[0]}\n{'0' * 32}\n\n", encoding="utf-8")
    out["plain"] = (d / "plain.txt", "plain", 3)
    (d / "plain16.txt").write_bytes(("\ufeff" + f"{hs(A)[2]}\r\n{hs(B)[2]}\r\n").encode("utf-16-le"))
    out["plain_utf16"] = (d / "plain16.txt", "plain", 2)
    (d / "set.csv").write_text(
        '"File Name";"MD5";"SHA-1";"Category"\n'
        f'"a.jpg";"{hs(A)[0]}";"{hs(A)[1]}";"1"\n"b.jpg";"{hs(B)[0]}";"zz";"2"\n"c.jpg";"";"";"3"\n', encoding="utf-8")
    out["csv"] = (d / "set.csv", "csv", 2)
    (d / "NSRLFile.txt").write_text(
        '"SHA-1","MD5","CRC32","FileName","FileSize","ProductCode","OpSystemCode","SpecialCode"\r\n'
        f'"{hs(A)[1].upper()}","{hs(A)[0].upper()}","AABBCCDD","alpha.dll",13,1,"WIN",""\r\n'
        f'"{hs(B)[1].upper()}","{hs(B)[0].upper()}","00000000","bravo, with comma.exe",13,2,"WIN",""\r\n'
        f'"{hs(A)[1].upper()}","{hs(A)[0].upper()}","AABBCCDD","alpha.dll",13,7,"WIN",""\r\n', encoding="utf-8")
    out["nsrl_legacy"] = (d / "NSRLFile.txt", "nsrl_legacy", 2)
    (d / "audit.hashdeep").write_text(
        "%%%% HASHDEEP-1.0\n%%%% size,md5,sha256,filename\n## Invoked from: /x\n"
        f"13,{hs(C)[0]},{hs(C)[2]},/evidence/c, with comma.txt\n", encoding="utf-8")
    out["hashdeep"] = (d / "audit.hashdeep", "hashdeep", 1)
    con = sqlite3.connect(d / "RDS_2024.03.1_modern_minimal.db")
    con.execute("CREATE TABLE FILE(sha256 VARCHAR NOT NULL, sha1 VARCHAR NOT NULL, md5 VARCHAR NOT NULL, "
                "crc32 VARCHAR, file_name VARCHAR, file_size INTEGER, package_id INTEGER)")
    con.execute("CREATE TABLE PKG(package_id INTEGER, name VARCHAR)")
    con.executemany("INSERT INTO FILE VALUES (?,?,?,?,?,?,?)",
                    [(hs(x)[2].upper(), hs(x)[1].upper(), hs(x)[0].upper(), "0", n, 13, 1)
                     for x, n in ((A, "a.dll"), (B, "b.dll"), (A, "a-copy.dll"))] + [("bad", "", "", "", "x", 0, 1)])
    con.commit()
    con.close()
    out["rdsv3"] = (d / "RDS_2024.03.1_modern_minimal.db", "nsrl_rdsv3", 2)
    vics = {"odata.metadata": "http://github.com/VICSDATAMODEL/ProjectVic/DataModels/1.2.xml/CUSTOM/$metadata#Cases",
            "value": [{"CaseNumber": "PV-1", "Contact": {"Name": "Q \"x\" {not json}"}, "Media": [
                {"MediaID": 1, "Category": 1, "MD5": hs(A)[0].upper(), "SHA1": hs(A)[1],
                 "MediaFiles": [{"FileName": "a.jpg", "MD5": "nested-not-a-record"}], "IsPrecategorized": True},
                {"MediaID": 2, "Category": 3, "MD5": hs(B)[0], "SHA1": None, "Comments": "esc \\\" [ ] { } , :"},
                {"MediaID": 3, "Category": 2, "MD5": "bad", "SHA1": "0" * 40},
                {"MediaID": 4, "Category": "1", "MD5": hs(A)[0], "SHA1": hs(A)[1]},
            ]}]}
    (d / "vics.json").write_text(json.dumps(vics, indent=2), encoding="utf-8")
    out["vics"] = (d / "vics.json", "vics_json", 2)
    caid = {"@odata.context": "https://caid.example/odata/$metadata#Cases",
            "value": [{"Media": [{"Category": 1, "MD5": hs(C)[0], "SHA1": hs(C)[1]},
                                 {"Category": 2, "MD5": hs(D)[0], "SHA1": hs(D)[1]}]}]}
    (d / "caid.json").write_bytes(b"\xef\xbb\xbf" + json.dumps(caid).encode("utf-8"))
    out["caid"] = (d / "caid.json", "caid_json", 2)
    return out


@pytest.mark.parametrize("key", ["plain", "plain_utf16", "csv", "nsrl_legacy", "hashdeep", "rdsv3", "vics", "caid"])
def test_import_formats(datadir, tmp_path, key):
    fx = make_fixtures(tmp_path / "fx")
    path, fmt, n = fx[key]
    assert L.detect_format(str(path))[0] == fmt
    s = L.import_file(str(path), f"set {key}", "known_bad", "desc", actor="QA")
    assert s["entry_count"] == n and s["format"] == fmt and s["category"] == "known_bad"
    assert s["source_sha256"] == file_sha(path) and s["source_size"] == os.path.getsize(path)
    assert s["source_file"] == os.path.abspath(path) and s["imported_by"] == "QA" and s["imported_at"].endswith("Z")
    con = sqlite3.connect(os.path.join(str(datadir), "hashsets.db"))
    rows = con.execute("SELECT md5, sha1, sha256, label FROM entries WHERE set_uid=?", (s["uid"],)).fetchall()
    assert len(rows) == n
    for r in rows:                                           # normalised: lowercase hex of the right length
        for v, ln in zip(r[:3], (32, 40, 64)):
            assert v is None or (len(v) == ln and v == v.lower() and int(v, 16) > 0)
    aud = con.execute("SELECT action, actor, target, detail FROM audit").fetchall()
    assert aud[-1][:3] == ("hashset.import", "QA", s["uid"])
    assert json.loads(aud[-1][3])["source_sha256"] == file_sha(path)
    con.close()
    st = s["stats"]
    labels = {r[3] for r in rows}
    if key == "plain":
        assert st["invalid_rows"] == 2 and st["duplicates"] == 1 and st["rows"] == 6   # 'not-a-hash' + zeros
        assert {"bravo.txt", "charlie.bin"} <= labels
        assert any(e["at"] == "line 5" for e in st["invalid_examples"])
    if key == "csv":
        assert st["invalid_fields"] == 1 and st["invalid_rows"] == 1
        assert labels == {"a.jpg [Category 1]", "b.jpg [Category 2]"}
    if key == "nsrl_legacy":
        assert labels == {"alpha.dll", "bravo, with comma.exe"} and st["duplicates"] == 1
        assert {(r[0], r[1]) for r in rows} == {hs(A)[:2], hs(B)[:2]}
    if key == "hashdeep":
        assert rows[0][:3] == (hs(C)[0], None, hs(C)[2]) and rows[0][3] == "/evidence/c, with comma.txt"
    if key == "rdsv3":
        assert st["table"] == "FILE" and st["invalid_rows"] == 1 and st["duplicates"] == 1
        assert {r[:3] for r in rows} == {hs(A), hs(B)} and labels == {"a-copy.dll", "b.dll"}  # MIN(label)
    if key == "vics":
        assert {r[:2] for r in rows} == {hs(A)[:2], (hs(B)[0], None)}
        assert labels == {"Category 1", "Category 3"} and st["invalid_rows"] == 1 and st["duplicates"] == 1
    if key == "caid":
        assert labels == {"Category 1", "Category 2"}


def test_json_tokenizer_chunk_boundaries():
    rnd = random.Random(7)
    media = []
    for i in range(300):
        b = f"m{i}".encode()
        media.append({"MediaID": i, "Category": rnd.choice([0, 1, 2, "3"]), "MD5": hs(b)[0].upper(),
                      "SHA1": hs(b)[1] if i % 3 else None, "Name": f"x\"y\\z{{[,:]}} ü 😀 {i}",
                      "Nested": {"MD5": "ignored", "List": [1, 2.5e-3, True, None, {"SHA1": "x"}]}})
    doc = json.dumps({"@odata.context": "vics", "value": [{"Media": media[:150]}, {"Media": media[150:]}]},
                     ensure_ascii=bool(rnd.getrandbits(1)))
    expected = [{"md5": m["MD5"], "category": m["Category"], **({"sha1": m["SHA1"]} if m["SHA1"] else {})}
                for m in media]

    def norm(recs):
        return [{k: (str(v) if k == "category" else v) for k, v in r.items()} for r in recs]
    whole = list(L.iter_json_records(L.json_tokens([doc])))
    assert norm(whole) == norm(expected)
    for _ in range(5):
        chunks, i = [], 0
        while i < len(doc):
            n = rnd.randint(1, 17)
            chunks.append(doc[i:i + n])
            i += n
        assert norm(L.iter_json_records(L.json_tokens(chunks))) == norm(expected)


def test_import_rejects(datadir, tmp_path):
    import zipfile
    with zipfile.ZipFile(tmp_path / "rds.zip", "w") as z:
        z.writestr("x.txt", "y")
    (tmp_path / "junk.txt").write_text("hello world\nthis is not a hash list\n")
    (tmp_path / "invalid.txt").write_text("# placeholders only\n" + "0" * 32 + "\n")
    (tmp_path / "empty.txt").write_bytes(b"")
    with pytest.raises(ValueError, match="ZIP"):
        L.detect_format(str(tmp_path / "rds.zip"))
    with pytest.raises(ValueError, match="Unrecognised"):
        L.import_file(str(tmp_path / "junk.txt"), "x", "known_bad")
    with pytest.raises(ValueError, match="No valid hashes"):
        L.import_file(str(tmp_path / "invalid.txt"), "x", "known_bad")
    with pytest.raises(ValueError, match="empty"):
        L.import_file(str(tmp_path / "empty.txt"), "x", "known_bad")
    with pytest.raises(ValueError, match="category"):
        L.import_file(str(tmp_path / "invalid.txt"), "x", "evil")
    with pytest.raises(ValueError, match="not found"):
        L.import_file(str(tmp_path / "missing.txt"), "x", "known_bad")
    assert L.list_sets() == []               # nothing half-imported


def test_import_cancel_leaves_nothing(datadir, tmp_path):
    p = tmp_path / "big.txt"
    p.write_text("".join(hashlib.sha256(str(i).encode()).hexdigest() + "\n" for i in range(50000)))
    with pytest.raises(L.ImportCancelled):
        L.import_file(str(p), "x", "known_bad", cancelled=lambda: True)
    assert L.list_sets() == []
    con = sqlite3.connect(os.path.join(str(datadir), "hashsets.db"))
    assert con.execute("SELECT COUNT(*) FROM entries").fetchone()[0] == 0
    con.close()


# ============================================================================ library API
def wait_lib_job(client, jid, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/hashsets/jobs/{jid}").json()
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.05)
    raise AssertionError("library job did not finish")


def test_library_api(datadir, tmp_path):
    fx = make_fixtures(tmp_path / "fx")
    with TestClient(create_app(str(tmp_path / "ws"))) as client:
        assert client.get("/api/hashsets").json() == []
        r = client.post("/api/hashsets/import", json={"path": str(fx["vics"][0]), "name": "Project VIC 2026-11",
                                                      "category": "known_bad", "description": "test"},
                        headers={"X-Examiner": "Examiner One"})
        assert r.status_code == 200, r.text
        j = wait_lib_job(client, r.json()["job_id"])
        assert j["status"] == "done" and j["kind"] == "hashset.import" and j["finished_at"], j
        assert j["result"]["entry_count"] == 2 and j["done"] == j["total"] == os.path.getsize(fx["vics"][0])
        sets = client.get("/api/hashsets").json()
        assert len(sets) == 1 and sets[0]["name"] == "Project VIC 2026-11" and sets[0]["imported_by"] == "Examiner One"
        uid = sets[0]["uid"]
        assert client.get(f"/api/hashsets/{uid}").json()["uid"] == uid
        assert client.get("/api/hashsets/jobs").json()[0]["id"] == j["id"]
        for body, frag in (({"path": str(fx["csv"][0]), "name": "", "category": "alert"}, "name"),
                           ({"path": str(fx["csv"][0]), "name": "x", "category": "bad"}, "category"),
                           ({"path": str(tmp_path / "nope.txt"), "name": "x", "category": "alert"}, "not found")):
            r = client.post("/api/hashsets/import", json=body)
            assert r.status_code == 400 and frag in r.json()["detail"], r.text
        assert client.get("/api/hashsets/jobs/nope").status_code == 404
        assert client.post("/api/hashsets/jobs/nope/cancel").status_code == 404
        r = client.delete(f"/api/hashsets/{uid}", headers={"X-Examiner": "Examiner One"})
        assert r.status_code == 200 and r.json()["deleted_entries"] == 2
        assert client.delete(f"/api/hashsets/{uid}").status_code == 404
        assert client.get(f"/api/hashsets/{uid}").status_code == 404
        aud = client.get("/api/hashsets/audit").json()
        assert [a["action"] for a in aud] == ["hashset.delete", "hashset.import"]
        assert aud[0]["actor"] == "Examiner One" and aud[0]["detail"]["entries"] == 2


# ============================================================================ matching on a built case
def build_case(ws, items: list[tuple]) -> Case:
    """items: (id, name, content bytes | None for a folder, custodian)"""
    case = Case.create(str(ws), "Hash Case", "", "QA")
    db = case.db
    cust = case.custodian_id("Alice")
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status, manifest_sha256) "
               "VALUES (1, 'Laptop', '/src', ?, ?, 'done', ?)", (cust, T0, "ab" * 32))
    db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, is_dir, category, custodian_id) "
               "VALUES (1, 1, 'ev1:/', 'Laptop', '', 1, 'Folder', ?)", (cust,))
    for iid, name, data, md5, sha1 in items:
        h = hs(data)
        db.execute("INSERT INTO items(id, evidence_id, parent_id, custodian_id, vpath, name, ext, size, category, "
                   "mtime, md5, sha1, sha256, text_len) VALUES (?,1,1,?,?,?,?,?,'Text',?,?,?,?,0)",
                   (iid, cust, f"ev1:/{name}", name, name.rsplit(".", 1)[-1], len(data), T0,
                    md5 or h[0], sha1 or h[1], h[2]))
        db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,'')", (iid, name, ""))
    db.commit()
    return case


@pytest.fixture
def matched(datadir, tmp_path):
    """Library with known_bad / known_good / alert / custom sets and a case matched against all of them."""
    E = b""                                   # zero-byte content (empty-file hashes are in the bad set)
    G, F, X = b"golf", b"foxtrot", b"xray"
    items = [(2, "a.txt", A, None, None), (3, "b.txt", B, None, None), (4, "conflict.txt", C, None, "1" * 40),
             (5, "empty.txt", E, None, None), (6, "good.dll", G, None, None), (7, "both.exe", F, None, None),
             (8, "alert.doc", X, None, None), (9, "other.txt", D, None, None), (10, "a-copy.txt", A, None, None)]
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "bad.txt").write_text(f"{hs(A)[2]}  a.bin\n{hs(F)[2]}\n{hs(E)[0]}\n", encoding="utf-8")
    (lib / "bad2.csv").write_text(f"md5,sha1,name\n{hs(B)[0]},,b-md5-only\n{hs(C)[0]},{hs(C)[1]},c-entry\n",
                                  encoding="utf-8")
    (lib / "good.txt").write_text(f"{hs(G)[1]}\n{hs(F)[1]}\n{hs(A)[0]}\n", encoding="utf-8")
    (lib / "alert.txt").write_text(f"{hs(X)[0]}  watch-list\n", encoding="utf-8")
    (lib / "custom.txt").write_text(f"{hs(D)[2]}\n", encoding="utf-8")
    sets = {k: L.import_file(str(lib / f), n, cat) for k, f, n, cat in (
        ("bad", "bad.txt", "Project VIC 2026-11", "known_bad"), ("bad2", "bad2.csv", "CAID extract", "known_bad"),
        ("good", "good.txt", "NSRL subset", "known_good"), ("alert", "alert.txt", "Watch list", "alert"),
        ("custom", "custom.txt", "My list", "custom"))}
    case = build_case(tmp_path / "ws", items)
    cid, path = case.id, case.path
    case.close()
    app = create_app(str(tmp_path / "ws"))
    with TestClient(app) as client:
        r = client.post(f"/api/cases/{cid}/hashsets/match", json={}, headers={"X-Examiner": "Examiner One"})
        assert r.status_code == 200, r.text
        job = wait_case_job(client, cid, r.json()["job_id"])
        assert job["status"] == "done", job
        yield {"client": client, "c": cid, "path": path, "sets": sets, "job": job, "lib": lib}


def wait_case_job(client, cid, jid, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/cases/{cid}/jobs/{jid}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def hits_of(path) -> dict:
    con = sqlite3.connect(os.path.join(path, "case.db"))
    out = {}
    for iid, name, cat, on, label in con.execute(
            "SELECT item_id, set_name, category, matched_on, label FROM hash_hits ORDER BY item_id, set_name"):
        out.setdefault(iid, []).append((name, cat, on, label))
    con.close()
    return out


def test_match_semantics(matched):
    h = hits_of(matched["path"])
    assert h[2] == [("NSRL subset", "known_good", "md5", None), ("Project VIC 2026-11", "known_bad", "sha256", "a.bin")]
    assert h[10] == h[2]                                                       # every copy is matched
    assert h[3] == [("CAID extract", "known_bad", "md5", "b-md5-only")]        # md5-only entry
    assert 4 not in h                                                          # md5 equal, sha1 differs: conflict
    assert 5 not in h                                                          # zero-byte item never matched
    assert h[6] == [("NSRL subset", "known_good", "sha1", None)]
    assert {x[1] for x in h[7]} == {"known_bad", "known_good"}
    assert h[8] == [("Watch list", "alert", "md5", "watch-list")]
    assert h[9] == [("My list", "custom", "sha256", None)]
    res = matched["job"]["result"]
    assert res["conflicts"] == 1 and res["conflict_items"] == [4] and res["excluded_zero_byte"] == 1
    assert res["items"] == 7 and res["hits"] == 10 and res["trigger"] == "manual"
    assert {s["name"]: s["hits"] for s in res["sets"]} == {"Project VIC 2026-11": 3, "CAID extract": 1,
                                                           "NSRL subset": 4, "Watch list": 1, "My list": 1}
    con = sqlite3.connect(os.path.join(matched["path"], "case.db"))
    a = con.execute("SELECT actor, detail FROM audit WHERE action='hashset.match'").fetchall()
    assert len(a) == 1 and a[0][0] == "Examiner One"
    d = json.loads(a[0][1])
    assert d["conflicts"] == 1 and {s["source_sha256"] for s in d["sets"]} == \
        {s["source_sha256"] for s in matched["sets"].values()} and "agree" in d["rule"]
    con.close()


def test_rematch_replaces_and_case_is_self_contained(matched):
    client, cid, path = matched["client"], matched["c"], matched["path"]
    good = matched["sets"]["good"]["uid"]
    before = hits_of(path)
    r = client.post(f"/api/cases/{cid}/hashsets/match", json={"set_uids": [good]})
    assert wait_case_job(client, cid, r.json()["job_id"])["status"] == "done"
    assert hits_of(path) == before                                     # replaced, not duplicated
    assert client.post(f"/api/cases/{cid}/hashsets/match", json={"set_uids": ["nope"]}).status_code == 404
    assert client.post(f"/api/cases/{cid}/hashsets/match", json={"set_uids": "x"}).status_code == 400
    assert client.delete(f"/api/hashsets/{good}").status_code == 200   # library set gone ...
    assert hits_of(path) == before                                     # ... the case keeps its snapshot
    r = client.post(f"/api/cases/{cid}/hashsets/match", json={"set_uids": [good]})   # explicit -> clears
    j = wait_case_job(client, cid, r.json()["job_id"])
    assert j["status"] == "done" and j["result"]["missing"] == [good]
    assert all(x[1] != "known_good" for v in hits_of(path).values() for x in v)


def search(client, cid, q="", **filters):
    r = client.post(f"/api/cases/{cid}/search", json={"q": q, "filters": filters, "page_size": 100})
    assert r.status_code == 200, r.text
    return r.json()


def ids(res) -> set:
    return {i["id"] for i in res["items"]}


def test_search_integration(matched):
    client, cid = matched["client"], matched["c"]
    allv = ids(search(client, cid))
    assert allv == set(range(2, 11))
    assert ids(search(client, cid, hash_category=["known_bad"])) == {2, 3, 7, 10}
    assert ids(search(client, cid, hash_category=["alert", "custom"])) == {8, 9}
    assert ids(search(client, cid, hide_known_good=True)) == allv - {6}     # 2/7/10 also known-bad: never hidden
    assert ids(search(client, cid, "hash:known_bad")) == {2, 3, 7, 10}
    assert ids(search(client, cid, "hash:known-bad,alert")) == {2, 3, 7, 8, 10}
    assert ids(search(client, cid, "hash:any")) == allv - {4, 5}
    assert ids(search(client, cid, "hash:none")) == {4, 5}
    assert ids(search(client, cid, "-hash:known_good")) == allv - {2, 6, 7, 10}
    assert ids(search(client, cid, "NOT hash:known_bad")) == allv - {2, 3, 7, 10}
    assert ids(search(client, cid, "-ext:txt")) == {6, 7, 8}
    assert "hash:" in search(client, cid, "hash:purple")["query_error"]
    res = search(client, cid)
    assert res["facets"]["hash_category"] == [
        {"value": "known_bad", "label": "Known bad", "count": 4}, {"value": "alert", "label": "Alert", "count": 1},
        {"value": "custom", "label": "Custom", "count": 1}, {"value": "known_good", "label": "Known good", "count": 4}]
    assert "hash_category" not in search(client, cid, "hash:none")["facets"]
    by = {i["id"]: i for i in res["items"]}
    assert [(x["category"], x["set_name"]) for x in by[7]["hash_hits"]] == [("known_bad", "Project VIC 2026-11"),
                                                                              ("known_good", "NSRL subset")]
    assert by[7]["hash_hits"][0]["matched_on"] == "sha256" and by[4]["hash_hits"] == []
    assert all(i["finding_count"] == 0 for i in res["items"])
    # finding_count: distinct findings targeting the item or linked to it by the examiner
    con = sqlite3.connect(os.path.join(matched["path"], "case.db"))
    for fid, item in ((1, 2), (2, 3)):
        con.execute("INSERT INTO findings(id, title, target_kind, item_id, provenance, created_at) "
                    "VALUES (?, 't', 'item', ?, '{}', 0)", (fid, item))
    # auto links are not counted (badge noise); examiner-added links are
    con.executemany("INSERT INTO finding_links(finding_id, kind, item_id, source, created_at) VALUES (?,?,?,?,0)",
                    [(1, "duplicate", 10, "auto"), (2, "related", 2, "examiner"), (1, "family", 2, "auto")])
    con.commit()
    con.close()
    by = {i["id"]: i for i in search(client, cid)["items"]}
    assert (by[2]["finding_count"], by[3]["finding_count"], by[10]["finding_count"], by[9]["finding_count"]) == \
        (2, 1, 0, 0)
    d = client.get(f"/api/cases/{cid}/items/7").json()                # ItemDetail is an ItemSummary too
    assert len(d["hash_hits"]) == 2 and d["finding_count"] == 0


def test_hits_endpoint_and_insights(matched):
    client, cid = matched["client"], matched["c"]
    r = client.get(f"/api/cases/{cid}/hashsets/hits").json()
    assert r["total"] == 7 and [s["category"] for s in r["sets"]][:2] == ["known_bad", "known_bad"]
    assert {s["set_name"]: s["items"] for s in r["sets"]}["Project VIC 2026-11"] == 3
    assert [i["id"] for i in r["items"]] == [2, 3, 7, 10, 8, 9, 6]      # known-bad, alert, custom, known-good
    assert all(i["hash_hits"] for i in r["items"])
    r = client.get(f"/api/cases/{cid}/hashsets/hits", params={"category": "known_bad"}).json()
    assert r["total"] == 4 and {s["category"] for s in r["sets"]} == {"known_bad"}
    uid = matched["sets"]["bad2"]["uid"]
    r = client.get(f"/api/cases/{cid}/hashsets/hits", params={"set_uid": uid}).json()
    assert r["total"] == 1 and r["items"][0]["id"] == 3
    r = client.get(f"/api/cases/{cid}/hashsets/hits", params={"page": 2, "page_size": 5}).json()
    assert r["total"] == 7 and len(r["items"]) == 2
    ins = client.get(f"/api/cases/{cid}/overview").json()["insights"]
    first = ins[0]
    assert first["level"] == "alert" and first["title"] == "4 items match 2 known-bad hash sets"
    assert first["action"] == {"view": "search", "params": {"filters": {"hash_category": ["known_bad"]}}}
    titles = [i["title"] for i in ins]
    assert "1 item matches alert set 'Watch list'" in titles and "1 item matches custom set 'My list'" in titles
    kg = next(i for i in ins if "known-good" in i["title"])
    assert kg["title"].startswith("1 item (") and " is known-good" in kg["title"]
    assert kg["action"]["params"]["filters"] == {"hide_known_good": True}


# ============================================================================ performance
def test_matching_performance(datadir, tmp_path):
    """300k-entry set (sha256 + md5) vs 30k items: matching must take a few seconds at most."""
    n_set, n_items = 300_000, 30_000
    p = tmp_path / "big.csv"
    with open(p, "w") as f:
        f.write("md5,sha256\n")
        for i in range(n_set):
            b = f"e{i}".encode()
            f.write(f"{hashlib.md5(b).hexdigest()},{hashlib.sha256(b).hexdigest()}\n")
    t = time.time()
    s = L.import_file(str(p), "big", "known_bad")
    t_import = time.time() - t
    assert s["entry_count"] == n_set
    case = Case.create(str(tmp_path / "ws"), "Perf", "", "QA")
    db = case.db
    db.execute("INSERT INTO evidence(id, label, source_root, added_at) VALUES (1, 'x', '/x', 0)")
    rows = []
    for i in range(n_items):
        b = f"e{i * 5}".encode() if i % 2 == 0 else f"other{i}".encode()      # every second item hits
        rows.append((i + 1, f"ev1:/f{i}", f"f{i}", 10, hashlib.md5(b).hexdigest(), hashlib.sha1(b).hexdigest(),
                     hashlib.sha256(b).hexdigest()))
    db.executemany("INSERT INTO items(id, evidence_id, vpath, name, size, md5, sha1, sha256) VALUES (?,1,?,?,?,?,?,?)",
                   rows)
    db.commit()
    case.close()
    con = HS.open_case_conn(case.path)
    t = time.time()
    res = HS.match_case(con, [s["uid"]])
    t_match = time.time() - t
    con.close()
    assert res["items"] == n_items // 2 and res["hits"] == n_items // 2
    print(f"\nimport {n_set} entries: {t_import:.1f}s; match vs {n_items} items: {t_match:.2f}s")
    assert t_match < 5, t_match


# ============================================================================ ingest finalise hook (demo data)
DEMO_FOLDER = "Seized_USB_Drive"


@pytest.fixture(scope="module")
def demo_ingest(tmp_path_factory):
    base = tmp_path_factory.mktemp("hsdemo")
    data = base / "appdata"
    old = os.environ.get("ANALYSER_DATA_DIR")
    os.environ["ANALYSER_DATA_DIR"] = str(data)
    try:
        from demo.make_demo_data import generate
        generate(str(base / "src"))
        src = base / "src" / DEMO_FOLDER
        bad = [src / "Tools" / "WalletSync_setup.exe", src / "SILVER_HARBOUR" / "wallet_backup.txt"]
        dcim = sorted((src / "DCIM_backup").iterdir())
        lib = base / "lib"
        lib.mkdir()
        (lib / "vics.json").write_text(json.dumps({"odata.metadata": "vics", "value": [{"Media": [
            {"Category": 1, "MD5": hs(p.read_bytes())[0].upper(), "SHA1": hs(p.read_bytes())[1]} for p in bad]}]}))
        (lib / "nsrl.csv").write_text("SHA-256,FileName\n" + "".join(f"{hs(p.read_bytes())[2]},{p.name}\n"
                                                                    for p in dcim))
        (lib / "alert.txt").write_text(hs((src / "SILVER_HARBOUR" / "containers.csv").read_bytes())[2] + "\n")
        (lib / "custom.txt").write_text(hs(dcim[0].read_bytes())[2] + "\n")
        sets = {c: L.import_file(str(lib / f), n, c) for f, n, c in (
            ("vics.json", "Project VIC 2026-11", "known_bad"), ("nsrl.csv", "NSRL photos", "known_good"),
            ("alert.txt", "Watch list", "alert"), ("custom.txt", "Custom list", "custom"))}
        ws = base / "ws"
        env = dict(os.environ, ANALYSER_DATA_DIR=str(data), USER="cli-examiner", USERNAME="cli-examiner",
                   PYTHONPATH=ROOT)

        def cli(*args):
            p = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, env=env, capture_output=True,
                               text=True, timeout=600)
            assert p.returncode == 0, p.stdout[-2000:] + p.stderr[-4000:]
            return p.stdout
        cid = cli("create-case", "--workspace", str(ws), "--name", "HS Demo", "--examiner", "QA").strip().split()[-1]
        cli("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src), "--custodian", "USB",
            "--password", "Harbour2024!")
        yield {"ws": ws, "c": cid, "path": str(ws / (cid + ".case")), "sets": sets, "src": src, "bad": bad,
               "dcim": dcim, "cli": cli}
    finally:
        if old is None:
            os.environ.pop("ANALYSER_DATA_DIR", None)
        else:
            os.environ["ANALYSER_DATA_DIR"] = old


def test_finalise_hook_order():
    from analyser.features import finalise_hooks
    names = [h.__module__.rsplit(".", 1)[-1] for h in finalise_hooks()]
    assert "hashsets" in names and "automation" in names
    assert names.index("hashsets") < names.index("automation")


def test_ingest_matches_library_sets(demo_ingest):
    con = sqlite3.connect(os.path.join(demo_ingest["path"], "case.db"))
    con.row_factory = sqlite3.Row
    hits = con.execute("SELECT i.name, h.set_name, h.category, h.matched_on FROM hash_hits h "
                       "JOIN items i ON i.id = h.item_id ORDER BY h.category, i.name").fetchall()
    got = {(r["name"], r["category"]) for r in hits}
    assert {(p.name, "known_bad") for p in demo_ingest["bad"]} <= got
    assert {(p.name, "known_good") for p in demo_ingest["dcim"]} <= got
    assert ("containers.csv", "alert") in got
    assert not any(r["category"] == "custom" for r in hits)          # custom sets are not matched automatically
    assert {r["matched_on"] for r in hits if r["category"] == "known_bad"} == {"sha1"}   # VICS: md5 + sha1
    a = con.execute("SELECT actor, detail FROM audit WHERE action='hashset.match'").fetchall()
    assert len(a) == 1 and a[0]["actor"] == "cli-examiner" and json.loads(a[0]["detail"])["trigger"] == "after_ingest"
    job = json.loads(con.execute("SELECT result FROM jobs WHERE kind='ingest'").fetchone()[0])
    assert job["hashsets"]["sets"] == 3 and job["hashsets"]["items"] >= 5
    assert job["automation"]["rules"] == 1                          # only the enabled default rule
    # automation (runs after hash matching): known-bad hits -> findings in 'Known-bad hash matches' (key)
    f = con.execute("SELECT f.*, ff.name AS folder FROM findings f JOIN finding_folders ff ON ff.id = f.folder_id "
                    "ORDER BY f.id").fetchall()
    assert sorted(r["title"] for r in f) == sorted(p.name for p in demo_ingest["bad"])
    for r in f:
        assert r["folder"] == "Known-bad hash matches" and r["significance"] == "key" and r["target_kind"] == "item"
        assert r["created_by"].startswith("automation:Known-bad hash hits")
        assert r["comment"].startswith("Created by automation rule 'Known-bad hash hits")
        p = json.loads(r["provenance"])
        it = con.execute("SELECT * FROM items WHERE id=?", (r["item_id"],)).fetchone()
        assert (p["sha256"], p["md5"], p["sha1"], p["vpath"], p["size"]) == \
            (it["sha256"], it["md5"], it["sha1"], it["vpath"], it["size"])
        assert p["evidence"]["label"] == DEMO_FOLDER and p["custodian"] == "USB" and p["tool_version"]
    run = con.execute("SELECT trigger, matched FROM automation_runs").fetchall()
    assert [tuple(x) for x in run] == [("after_ingest", 2)]
    con.close()


def test_ingest_search_and_summary(demo_ingest):
    with TestClient(create_app(str(demo_ingest["ws"]))) as client:
        c = demo_ingest["c"]
        res = search(client, c, "hash:known_bad")
        assert {i["name"] for i in res["items"]} == {p.name for p in demo_ingest["bad"]}
        assert all(i["finding_count"] >= 1 and i["hash_hits"][0]["category"] == "known_bad" for i in res["items"])
        names = {i["name"] for i in search(client, c, hide_known_good=True)["items"]}
        assert not names & {p.name for p in demo_ingest["dcim"]}
        ins = client.get(f"/api/cases/{c}/overview").json()["insights"]
        assert ins[0]["title"] == "2 items match known-bad set 'Project VIC 2026-11'"


def test_second_ingest_is_idempotent(demo_ingest):
    """A second evidence folder re-matches the whole case: hits replaced, findings not duplicated."""
    extra = demo_ingest["ws"].parent / "extra"
    extra.mkdir()
    (extra / "copy_of_wallet.txt").write_bytes(demo_ingest["bad"][1].read_bytes())
    demo_ingest["cli"]("ingest", "--workspace", str(demo_ingest["ws"]), "--case", demo_ingest["c"], "--path",
                       str(extra), "--custodian", "USB-2")
    con = sqlite3.connect(os.path.join(demo_ingest["path"], "case.db"))
    n_hits = con.execute("SELECT COUNT(*) FROM hash_hits WHERE category='known_bad'").fetchone()[0]
    assert n_hits == 3
    titles = [r[0] for r in con.execute("SELECT title FROM findings ORDER BY id")]
    assert sorted(titles) == sorted([p.name for p in demo_ingest["bad"]] + ["copy_of_wallet.txt"])
    assert con.execute("SELECT COUNT(*) FROM audit WHERE action='hashset.match'").fetchone()[0] == 2
    assert [r[0] for r in con.execute("SELECT matched FROM automation_runs ORDER BY id")] == [2, 3]
    con.close()
