"""API tests: every endpoint group, query language, Range, keyword job, export, performance."""
from __future__ import annotations

import hashlib
import io
import json
import os
import random
import sqlite3
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.api.search import parse_query
from analyser.core.case import Case

T0 = 1710000000.0  # 2024-03-09


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def build_case(workspace: str, src_dir: str) -> str:
    """Create a case and populate it directly through the schema (no ingest dependency)."""
    case = Case.create(workspace, "Operation Test", "Fixture case", "Examiner One")
    db = case.db
    alice = case.custodian_id("Alice")
    bob = case.custodian_id("Bob")
    os.makedirs(src_dir, exist_ok=True)
    with open(os.path.join(src_dir, "notes.txt"), "wb") as f:
        f.write(b"loose notes on the source disk about the meeting")
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status, item_count, total_bytes,"
               " manifest_sha256) VALUES (1, 'Laptop', ?, ?, ?, 'done', 14, 5000, ?)",
               (src_dir, alice, T0, "ab" * 32))
    blobs = {
        "zip": b"PK\x03\x04 fake zip bytes " * 10,
        "eml": b"From: bob@x.test\r\nTo: alice@x.test\r\nSubject: Re: invoice\r\n\r\nSee the invoice attached.",
        "pdf": b"%PDF-1.4 invoice for cocaine shipment " + bytes(range(256)) * 40,  # ~10 KB, binary
        "thumb": b"\xff\xd8\xff\xe0 fake jpeg thumb",
        "jpg": b"\xff\xd8\xff\xe0 fake jpeg photo" * 100,
        "html": b"<html><script>alert(1)</script>hello</html>",
    }
    sha = {k: case.cas.put_bytes(v) for k, v in blobs.items()}
    rows = [
        # id, parent, family, cust, vpath, name, ext, is_dir, is_cont, depth, size, mime, cat, mism, mtime, doc_time,
        # sha256, stored, thumb, status, is_dup, dup_of, text_len, near_dup
        (1, None, None, alice, "ev1:/", "Laptop", "", 1, 0, 0, None, None, "Folder", 0, T0, None, None, 0, None, "ok", 0, None, 0, None),
        (2, 1, None, alice, "ev1:/Mail", "Mail", "", 1, 0, 0, None, None, "Folder", 0, T0, None, None, 0, None, "ok", 0, None, 0, None),
        (3, 2, None, alice, "ev1:/Mail/export.zip", "export.zip", "zip", 0, 1, 0, len(blobs["zip"]), "application/zip", "Archive", 0, T0, None, sha["zip"], 1, None, "ok", 0, None, 0, None),
        (4, 3, 4, alice, "ev1:/Mail/export.zip!/bob.eml", "bob.eml", "eml", 0, 1, 1, len(blobs["eml"]), "message/rfc822", "Email", 0, T0 + 10, T0 + 100, sha["eml"], 1, None, "ok", 0, None, 60, None),
        (5, 4, 4, alice, "ev1:/Mail/export.zip!/bob.eml!/invoice.pdf", "invoice.pdf", "pdf", 0, 0, 2, len(blobs["pdf"]), "application/pdf", "PDF", 0, T0 + 10, T0 + 50, sha["pdf"], 1, None, "ok", 0, None, 80, 5),
        (6, 1, 6, alice, "ev1:/copy-of-invoice.pdf", "copy-of-invoice.pdf", "pdf", 0, 0, 0, len(blobs["pdf"]), "application/pdf", "PDF", 0, T0 + 20, T0 + 50, sha["pdf"], 1, None, "ok", 1, 5, 80, 5),
        (7, 1, 7, alice, "ev1:/notes.txt", "notes.txt", "txt", 0, 0, 0, 48, "text/plain", "Text", 0, T0 + 86400 * 40, None, _sha(b"x"), 0, None, "ok", 0, None, 48, None),
        (8, 1, 8, bob, "ev1:/photo.jpg", "photo.jpg", "jpg", 0, 0, 0, len(blobs["jpg"]), "image/jpeg", "Picture", 0, T0 + 86400 * 400, T0 + 86400 * 399, sha["jpg"], 1, sha["thumb"], "ok", 0, None, 0, None),
        (9, 1, None, bob, "ev1:/secret.zip", "secret.zip", "zip", 0, 1, 0, 5000, "application/zip", "Archive", 0, T0, None, _sha(b"s"), 0, None, "encrypted", 0, None, 0, None),
        (10, 1, 10, bob, "ev1:/holiday.jpg", "holiday.jpg", "jpg", 0, 0, 0, 20 * 1024 * 1024, "application/pdf", "PDF", 1, T0, None, _sha(b"h"), 0, None, "ok", 0, None, 30, None),
        (11, 1, 11, bob, "ev1:/chat.db", "chat.db", "db", 0, 0, 0, 4096, "application/x-sqlite3", "Chat", 0, T0 + 3600, None, _sha(b"c"), 0, None, "ok", 0, None, 200, None),
        (12, 1, 12, alice, "ev1:/page.html", "page.html", "html", 0, 0, 0, len(blobs["html"]), "text/html", "Web Page", 0, T0, None, sha["html"], 1, None, "ok", 0, None, 5, None),
        (13, 1, 13, alice, "ev1:/e-mail list (final).txt", "e-mail list (final).txt", "txt", 0, 0, 0, 100, "text/plain", "Text", 0, T0, None, _sha(b"e"), 0, None, "ok", 0, None, 100, None),
        (14, 1, 14, bob, "ev1:/reply.eml", "reply.eml", "eml", 0, 0, 0, 300, "message/rfc822", "Email", 0, T0 + 200, T0 + 200, _sha(b"r"), 0, None, "ok", 0, None, 40, None),
    ]
    db.executemany(
        "INSERT INTO items(id, parent_id, family_id, custodian_id, vpath, name, ext, is_dir, is_container, archive_depth,"
        " size, mime, category, ext_mismatch, mtime, doc_time, sha256, stored, thumb_sha256, status, is_duplicate, dup_of,"
        " text_len, near_dup_group, evidence_id, md5, meta) VALUES (" + ",".join("?" * 24) + ",1,'d41d8cd98f00b204e9800998ecf8427e','{\"author\":\"Bob\"}')",
        rows)
    fts = [
        (3, "export.zip", "", ""),
        (4, "bob.eml", "See the invoice attached. Payment by bank transfer before Friday.", "Re: invoice"),
        (5, "invoice.pdf", "Invoice for cocaine shipment. Cash deposit of 5000 EUR. Card 4111 1111 1111 1111.", "author Bob"),
        (6, "copy-of-invoice.pdf", "Invoice for cocaine shipment. Cash deposit of 5000 EUR. Card 4111 1111 1111 1111.", "author Bob"),
        (7, "notes.txt", "loose notes on the source disk about the meeting", ""),
        (8, "photo.jpg", "", "camera Canon"),
        (10, "holiday.jpg", "transfer receipt hidden as picture", ""),
        (11, "chat.db", "bob: the shipment arrives tuesday\ncarol: bring the cash", ""),
        (12, "page.html", "hello", ""),
        (13, "e-mail list (final).txt", "contacts: alice@x.test carol@y.test \U0001F600 emoji then invoice", ""),
        (14, "reply.eml", "Thanks, transfer done. Mention ünïcödé café.", "Re: invoice"),
    ]
    db.executemany("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)", fts)
    db.executemany(
        "INSERT INTO emails(item_id, message_id, in_reply_to, thread_id, subject, from_addr, from_name, to_addrs, cc_addrs,"
        " bcc_addrs, sent_at, attachment_count) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [(4, "<m1@x>", None, 1, "Re: invoice", "bob@x.test", "Bob Builder", '["alice@x.test"]', '["carol@y.test"]', "[]", T0 + 100, 1),
         (14, "<m2@x>", "<m1@x>", 1, "Re: invoice", "alice@x.test", "Alice A", '["bob@x.test"]', "[]", "[]", T0 + 200, 0)])
    arts = [
        (1, 11, "chat.message", "Chat", T0 + 3600, "bob: the shipment arrives tuesday", '{"from":"bob","body":"the shipment arrives tuesday"}', "table=msg;rowid=1"),
        (2, 11, "chat.message", "Chat", T0 + 3700, "carol: bring the cash", '{"from":"carol","body":"bring the cash"}', "table=msg;rowid=2"),
        (3, 11, "web.search", "Web History", T0 + 3800, "how to launder cash", '{"q":"how to launder cash"}', "table=s;rowid=1"),
        (4, 8, "media.gps", "Picture", T0 + 86400 * 399, "52.37, 4.89", '{"lat":52.37,"lon":4.89}', None),
    ]
    db.executemany("INSERT INTO artifacts(id, item_id, type, category, ts, title, data, locator) VALUES (?,?,?,?,?,?,?,?)", arts)
    db.executemany("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)",
                   [(a[0], a[5], json.loads(a[6]).get("body", "")) for a in arts])
    db.executemany("INSERT INTO comms(item_id, artifact_id, channel, sender, recipient, ts) VALUES (?,?,?,?,?,?)", [
        (4, None, "email", "bob@x.test", "alice@x.test", T0 + 100),
        (4, None, "email", "bob@x.test", "carol@y.test", T0 + 100),
        (14, None, "email", "alice@x.test", "bob@x.test", T0 + 200),
        (11, 1, "chat", "bob", "carol", T0 + 3600),
        (11, 2, "chat", "carol", "bob", T0 + 3700),
    ])
    db.executemany("INSERT INTO entities(id, type, value, display) VALUES (?,?,?,?)", [
        (1, "email", "alice@x.test", "alice@x.test"), (2, "card", "4111111111111111", "4111 1111 1111 1111"),
        (3, "phone", "+31612345678", "+31 6 1234 5678")])
    db.executemany("INSERT INTO entity_hits(entity_id, item_id, count) VALUES (?,?,?)", [
        (1, 4, 1), (1, 13, 1), (1, 14, 2), (2, 5, 1), (2, 6, 1), (3, 11, 3)])
    db.commit()
    path = case.path
    case.close()
    return path


@pytest.fixture()
def env(tmp_path):
    ws = str(tmp_path / "ws")
    path = build_case(ws, str(tmp_path / "src"))
    app = create_app(ws)
    with TestClient(app) as client:
        yield client, path, app


def wait_job(client, cid, job_id, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/cases/{cid}/jobs/{job_id}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job timeout")


C = "Operation-Test"


def search(client, **body):
    r = client.post(f"/api/cases/{C}/search", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def ids(res):
    return sorted(i["id"] for i in res["items"])


# ----------------------------------------------------------------- parsing
@pytest.mark.parametrize("q,expect", [
    ("alice@x.test", '"alice@x.test"'),
    ("cocaine shipment", '"cocaine" "shipment"'),
    ('"bank transfer" OR wire', '"bank transfer" OR "wire"'),
    ("transf*", '"transf"*'),
    ("NEAR(cash deposit, 5)", 'NEAR("cash" "deposit", 5)'),
    ("name:invoice", 'name : "invoice"'),
    ("name:(invoice OR receipt)", 'name : ( "invoice" OR "receipt" )'),
    ("foo AND", '"foo"'),
    ("((a OR b", '( ( "a" OR "b" ) )'),
    ("e-mail x.y", '"e-mail" "x.y"'),
    ("a NOT b", '"a" NOT "b"'),
    ("-spam ham", '("ham") NOT ("spam")'),
    ("*** ??? )(", ""),
])
def test_parse_query(q, expect):
    assert parse_query(q).match == expect


def test_parse_shortcuts():
    pq = parse_query('ext:pdf,docx cat:"Web History" from:bob@x.test custodian:Bob tag:Hot size>10mb '
                     'after:2024-01-01 before:2024-06-30 status:encrypted dup:no invoice')
    assert pq.shortcuts["ext"] == ["pdf", "docx"]
    assert pq.shortcuts["category"] == ["Web History"]
    assert pq.shortcuts["from"] == ["bob@x.test"]
    assert pq.size_ops == [(">", 10 * 1024 * 1024)]
    assert pq.match == '"invoice"'


# ------------------------------------------------------------------ cases
def test_cases_and_overview(env):
    client, path, _ = env
    r = client.get("/api/cases").json()
    assert r[0]["id"] == C and r[0]["created_at"].endswith("Z")
    r = client.post("/api/cases", json={"name": "New Case", "examiner": "X"})
    assert r.status_code == 200 and r.json()["id"] == "New-Case"
    assert client.post("/api/cases", json={"name": "  "}).status_code == 400
    d = client.get(f"/api/cases/{C}").json()
    assert d["evidence"][0]["label"] == "Laptop" and d["evidence"][0]["custodian"] == "Alice"
    assert d["running_jobs"] == []
    for bad in ("nope", "%2E%2E", "..%2F..%2Fetc", "a\\b", ".hidden"):
        assert client.get(f"/api/cases/{bad}").status_code == 404
    ov = client.get(f"/api/cases/{C}/overview").json()
    assert ov["totals"]["folders"] == 2 and ov["totals"]["emails"] == 2 and ov["totals"]["duplicates"] == 1
    assert {"value": "encrypted", "count": 1} in ov["by_status"]
    titles = " | ".join(i["title"] for i in ov["insights"])
    assert "1 encrypted item" in titles and "extension that does not match" in titles
    assert "Payment card numbers found in 2 items" in titles
    enc = next(i for i in ov["insights"] if "encrypted" in i["title"])
    assert enc["action"] == {"view": "search", "params": {"filters": {"status": ["encrypted"]}}}
    assert ov["top_senders"][0]["address"] in ("bob@x.test", "alice@x.test")
    assert ov["insights"][0]["level"] == "alert"


def test_categories_tree(env):
    client, *_ = env
    cats = client.get(f"/api/cases/{C}/categories").json()
    assert [g["group"] for g in cats][0] == "Communication"
    flat = {c["category"]: c["count"] for g in cats for c in g["categories"]}
    assert flat["PDF"] == 3 and flat["Calendar"] == 0 and flat["Folder"] == 2
    roots = client.get(f"/api/cases/{C}/tree").json()
    assert roots[0]["id"] == 1 and roots[0]["child_count"] > 5
    kids = client.get(f"/api/cases/{C}/tree", params={"parent_id": 1}).json()
    assert kids[0]["name"] == "Mail"  # folders/containers first
    assert client.get(f"/api/cases/{C}/tree", params={"parent_id": 999}).status_code == 404


# ----------------------------------------------------------------- search
def test_search_basic(env):
    client, *_ = env
    r = search(client)
    assert r["total"] == 12  # dirs excluded
    assert set(r["facets"]) == {"category", "group", "ext", "custodian", "status", "tag", "year", "entity_type",
                                "size_band", "sender", "recipient"}   # address facets: result contains e-mails
    r = search(client, include_dirs=True, facets=False)
    assert r["total"] == 14 and "facets" not in r
    r = search(client, q="cocaine shipment")
    assert ids(r) == [5, 6]
    assert "<mark>cocaine</mark>" in r["items"][0]["snippet"] and r["items"][0]["score"] > 0
    r = search(client, q="alice@x.test")
    assert 13 in ids(r)
    r = search(client, q='"bank transfer"')
    assert ids(r) == [4]
    r = search(client, q="transf*")
    assert set(ids(r)) == {4, 10, 14}
    r = search(client, q="NEAR(cash deposit, 2)")
    assert ids(r) == [5, 6]
    r = search(client, q="name:invoice")
    assert ids(r) == [5, 6]
    r = search(client, q="invoice -cocaine")
    assert 5 not in ids(r) and 4 in ids(r)
    r = search(client, q="-invoice -cocaine")
    assert 5 not in ids(r) and 7 in ids(r)
    r = search(client, q="cafe")  # diacritics folded
    assert ids(r) == [14]
    r = search(client, q="meta:canon")
    assert ids(r) == [8]
    r = search(client, q="invoice")  # names match too
    assert {4, 5, 6, 13, 14} <= set(ids(r))


def test_search_html_escaped_snippet(env):
    client, path, _ = env
    con = sqlite3.connect(os.path.join(path, "case.db"))
    con.execute("UPDATE fts_items SET content='<script>alert(1)</script> cocaine & co' WHERE rowid=12")
    con.commit()
    con.close()
    r = search(client, q="cocaine")
    s = next(i["snippet"] for i in r["items"] if i["id"] == 12)
    assert "<script>" not in s and "&lt;script&gt;" in s and "<mark>cocaine</mark>" in s and "&amp;" in s


@pytest.mark.parametrize("q", ['"', "(", ")", "AND", "NEAR(", "name:", ":::", "a OR OR b", "\\", "'; DROP TABLE items;--",
                               "NOT", "-", "\x00", "x" * 5000, '{name}: "a"', "^a", "a + b", "NEAR(a b, x)"])
def test_search_garbage_never_500(env, q):
    client, *_ = env
    r = client.post(f"/api/cases/{C}/search", json={"q": q})
    assert r.status_code == 200, r.text


def test_search_query_error(env):
    client, *_ = env
    r = search(client, q="after:notadate")
    assert "query_error" in r and r["items"] == []
    r = search(client, q="dup:maybe")
    assert "query_error" in r


def test_search_shortcuts(env):
    client, *_ = env
    assert ids(search(client, q="ext:pdf")) == [5, 6, 10] or ids(search(client, q="ext:pdf")) == [5, 6]
    assert ids(search(client, q="ext:pdf")) == [5, 6]
    assert ids(search(client, q="cat:pdf")) == [5, 6, 10]
    assert ids(search(client, q='category:"Web Page"')) == [12]
    assert ids(search(client, q="cat:communication")) == [4, 11, 14]
    assert ids(search(client, q="from:bob@x.test")) == [4]
    assert ids(search(client, q="from:alice")) == [14]
    assert ids(search(client, q="to:carol")) == [4]
    assert ids(search(client, q="custodian:bob")) == [8, 9, 10, 11, 14]
    assert ids(search(client, q="size>10mb")) == [10]
    assert ids(search(client, q="status:encrypted")) == [9]
    assert 6 not in ids(search(client, q="dup:no ext:pdf"))
    assert ids(search(client, q="after:2025-01-01")) == [8]
    assert 8 not in ids(search(client, q="before:2024-12-31"))
    assert ids(search(client, q="in:archive")) == [4, 5]
    assert ids(search(client, q="has:attachment")) == [4]
    assert ids(search(client, q="tag:nothing")) == []
    assert ids(search(client, q="ext:pdf cocaine dup:no")) == [5]


def test_search_filters_sort_paging(env):
    client, *_ = env
    f = lambda **kw: ids(search(client, filters=kw))  # noqa: E731
    assert f(category=["PDF"]) == [5, 6, 10]
    assert f(group=["Communication"]) == [4, 11, 14]
    assert f(ext=[".PDF".lower()]) == [5, 6]
    assert f(custodian=["Alice"]) == [3, 4, 5, 6, 7, 12, 13]
    assert f(evidence=[1], status=["encrypted"]) == [9]
    assert f(entity=[1, 2]) == []
    assert f(entity=[2]) == [5, 6]
    assert f(date_from="2025-01-01") == [8]
    assert f(date_from="2024-03-09", date_to="2024-03-09", date_field="mtime") == [3, 4, 5, 6, 9, 10, 11, 12, 13, 14]
    assert f(date_from="2024-03-09T16:00:00Z", date_field="sent_at") == [4, 14]
    assert f(size_min=10 * 1024 * 1024) == [10]
    assert f(in_archive=True) == [4, 5]
    assert f(has_text=False) == [3, 8, 9]
    assert f(ext_mismatch=True) == [10]
    assert 6 not in f(hide_duplicates=True)
    assert f(family_id=4) == [4, 5]
    assert f(parent_id=4) == [5]
    assert f(thread_id=1) == [4, 14]
    assert f(near_dup_group=5) == [5, 6]
    assert f(**{"from": ["bob@x.test"]}) == [4]
    assert f(to=["bob@x.test"]) == [14]
    assert f(ids=[5, 7]) == [5, 7]
    assert f(ids=[]) == []
    assert f(category=["Folder"]) == [1, 2]
    r = search(client, sort={"field": "size", "dir": "desc"}, page_size=2)
    assert r["items"][0]["id"] == 10 and len(r["items"]) == 2 and r["total"] == 12
    r2 = search(client, sort={"field": "size", "dir": "desc"}, page_size=2, page=2)
    assert not set(ids(r)) & set(ids(r2))
    r = search(client, sort={"field": "name", "dir": "asc"})
    names = [i["name"].lower() for i in r["items"]]
    assert names == sorted(names)
    r = search(client, q="invoice", facets=True)
    assert {f["value"] for f in r["facets"]["category"]} >= {"PDF", "Email"}
    assert r["facets"]["entity_type"][0]["value"] in ("card", "email")
    bad = client.post(f"/api/cases/{C}/search", json={"filters": {"date_from": "garbage"}})
    assert bad.status_code == 400 and "date_from" in bad.json()["detail"]
    assert client.post(f"/api/cases/{C}/search", json={"sort": {"field": "zzz"}}).status_code == 400


def test_item_summary_shape(env):
    client, *_ = env
    it = next(i for i in search(client, filters={"ids": [4]})["items"])
    for k in ("id", "name", "vpath", "ext", "category", "mime", "size", "mtime", "ctime", "doc_time", "custodian",
              "evidence_id", "status", "is_dir", "is_container", "archive_depth", "is_duplicate", "family_id",
              "parent_id", "child_count", "has_thumb", "ext_mismatch", "tags", "email"):
        assert k in it
    assert it["child_count"] == 1 and it["custodian"] == "Alice" and it["doc_time"] == "2024-03-09T16:01:40Z"
    assert it["email"] == {"from": "bob@x.test", "from_name": "Bob Builder", "to": ["alice@x.test"],
                           "subject": "Re: invoice", "sent_at": "2024-03-09T16:01:40Z", "attachment_count": 1}


# --------------------------------------------------------------- items
def test_item_detail(env):
    client, *_ = env
    d = client.get(f"/api/cases/{C}/items/5").json()
    assert [a["id"] for a in d["ancestors"]] == [1, 2, 3, 4]
    assert d["ancestors"][2]["is_container"] is True
    assert [x["id"] for x in d["family"]] == [4]
    assert [x["id"] for x in d["duplicates"]] == [6]
    assert [x["id"] for x in d["near_duplicates"]] == [6]
    assert d["entities"][0]["type"] == "card" and d["meta"] == {"author": "Bob"}
    assert d["stored"] is True and d["sha256"] and d["text_len"] == 80 and d["artifact_count"] == 0
    e = client.get(f"/api/cases/{C}/items/4").json()["email"]
    assert e["cc"] == ["carol@y.test"] and e["thread_count"] == 2 and e["message_id"] == "<m1@x>"
    assert client.get(f"/api/cases/{C}/items/999").status_code == 404
    ch = client.get(f"/api/cases/{C}/items/1/children", params={"page_size": 3}).json()
    assert ch["total"] == 10 and len(ch["items"]) == 3 and ch["items"][0]["name"] == "Mail"


def test_content_range_and_download(env):
    client, path, app = env
    pdf = client.get(f"/api/cases/{C}/items/5/content")
    assert pdf.status_code == 200 and pdf.headers["content-type"].startswith("application/pdf")
    full = pdf.content
    assert len(full) == int(pdf.headers["content-length"]) and full.startswith(b"%PDF")
    r = client.get(f"/api/cases/{C}/items/5/content", headers={"Range": "bytes=10-19"})
    assert r.status_code == 206 and r.content == full[10:20]
    assert r.headers["content-range"] == f"bytes 10-19/{len(full)}"
    r = client.get(f"/api/cases/{C}/items/5/content", headers={"Range": "bytes=-5"})
    assert r.status_code == 206 and r.content == full[-5:]
    r = client.get(f"/api/cases/{C}/items/5/content", headers={"Range": "bytes=100-"})
    assert r.content == full[100:]
    r = client.get(f"/api/cases/{C}/items/5/content", headers={"Range": f"bytes={len(full)}-"})
    assert r.status_code == 416
    r = client.get(f"/api/cases/{C}/items/5/content", params={"download": 1})
    assert r.headers["content-disposition"].startswith("attachment") and "invoice.pdf" in r.headers[
        "content-disposition"]
    # not stored, read from source path
    r = client.get(f"/api/cases/{C}/items/7/content")
    assert r.status_code == 200 and r.content.startswith(b"loose notes")
    # not stored, no source -> clear 404
    r = client.get(f"/api/cases/{C}/items/9/content")
    assert r.status_code == 404 and "not stored" in r.json()["detail"]
    assert client.get(f"/api/cases/{C}/items/1/content").status_code == 404
    # risky html is sandboxed
    r = client.get(f"/api/cases/{C}/items/12/content")
    assert "sandbox" in r.headers["content-security-policy"]
    app.state.ca.audit_flush()
    a = client.get(f"/api/cases/{C}/audit").json()
    assert any(x["action"] == "item.export" and x["target"] == "5" for x in a["items"])


def test_text_hex_thumb(env):
    client, *_ = env
    t = client.get(f"/api/cases/{C}/items/5/text", params={"q": "cocaine OR \"cash deposit\" ext:pdf"}).json()
    spans = [t["text"][a:b].lower() for a, b in t["highlights"]]
    assert spans == ["cocaine", "cash deposit"] and t["truncated"] is False and t["length"] == len(t["text"])
    # UTF-16 offsets after an astral-plane emoji (JS string indices)
    t = client.get(f"/api/cases/{C}/items/13/text", params={"q": "invoice"}).json()
    (a, b), = t["highlights"]
    u16 = t["text"].encode("utf-16-le")
    assert u16[a * 2:b * 2].decode("utf-16-le") == "invoice"
    assert client.get(f"/api/cases/{C}/items/9/text").json()["text"] == ""
    h = client.get(f"/api/cases/{C}/items/5/hex", params={"offset": 2, "length": 6}).json()
    import base64
    assert base64.b64decode(h["data_b64"]) == b"DF-1.4" and h["total"] > 10000
    assert client.get(f"/api/cases/{C}/items/8/thumb").content.startswith(b"\xff\xd8")
    assert client.get(f"/api/cases/{C}/items/5/thumb").status_code == 404


# ----------------------------------------------------------- analytics
def test_artifacts_entities(env):
    client, *_ = env
    a = client.get(f"/api/cases/{C}/artifacts").json()
    assert a["total"] == 4 and a["items"][0]["ts"] >= a["items"][1]["ts"]
    assert {t["value"] for t in a["types"]} == {"chat.message", "web.search", "media.gps"}
    a = client.get(f"/api/cases/{C}/artifacts", params={"type": "chat.message", "q": "cash"}).json()
    assert a["total"] == 1 and a["items"][0]["data"]["from"] == "carol" and a["items"][0]["item_name"] == "chat.db"
    a = client.get(f"/api/cases/{C}/artifacts", params={"item_id": 8}).json()
    assert a["total"] == 1
    e = client.get(f"/api/cases/{C}/entities").json()
    assert e["total"] == 3 and e["items"][0]["value"] == "alice@x.test" and e["items"][0]["items"] == 3
    assert sorted(e["items"][0]["custodians"]) == ["Alice", "Bob"]
    e = client.get(f"/api/cases/{C}/entities", params={"type": "card"}).json()
    assert e["total"] == 1 and {t["value"] for t in e["types"]} == {"email", "card", "phone"}
    d = client.get(f"/api/cases/{C}/entities/2").json()
    assert d["entity"]["type"] == "card" and [i["id"] for i in d["items"]] == [5, 6]
    assert client.get(f"/api/cases/{C}/entities/99").status_code == 404


def test_graph_timeline(env):
    client, *_ = env
    g = client.get(f"/api/cases/{C}/graph").json()
    ids_ = {n["id"]: n for n in g["nodes"]}
    assert ids_["bob@x.test"]["label"] == "Bob Builder" and ids_["bob@x.test"]["type"] == "email"
    e = next(e for e in g["edges"] if {e["source"], e["target"]} == {"alice@x.test", "bob@x.test"})
    assert e["weight"] == 2 and e["channels"] == ["email"]
    g = client.get(f"/api/cases/{C}/graph", params={"channel": "chat"}).json()
    assert {n["id"] for n in g["nodes"]} == {"bob", "carol"}
    g = client.get(f"/api/cases/{C}/graph", params={"focus": "carol@y.test"}).json()
    assert {n["id"] for n in g["nodes"]} == {"carol@y.test", "bob@x.test"}
    m = client.get(f"/api/cases/{C}/graph/messages", params={"a": "alice@x.test", "b": "bob@x.test"}).json()
    assert m["total"] == 2 and m["items"][0]["title"] == "Re: invoice"
    t = client.get(f"/api/cases/{C}/timeline").json()
    assert t["bucket"] == "month" and t["buckets"][0]["t"] == "2024-03-01T00:00:00Z"
    assert len(t["buckets"]) == 14  # gap-filled months 2024-03 .. 2025-04
    assert sum(b["count"] for b in t["buckets"]) == 12 + 4
    t = client.get(f"/api/cases/{C}/timeline", params={"date_from": "2024-03-09", "date_to": "2024-03-09"}).json()
    assert t["bucket"] == "hour"
    t = client.get(f"/api/cases/{C}/timeline", params={"category": "Chat", "bucket": "day"}).json()
    assert sum(b["count"] for b in t["buckets"]) == 3 and "Chat" in t["buckets"][0]["by_category"]
    t = client.get(f"/api/cases/{C}/timeline", params={"q": "cash"}).json()
    assert sum(b["count"] for b in t["buckets"]) >= 3
    ev = client.get(f"/api/cases/{C}/timeline/events", params={"category": "Chat"}).json()
    assert ev["total"] == 3 and ev["items"][0]["kind"] in ("item", "artifact")
    ev = client.get(f"/api/cases/{C}/timeline/events", params={"page_size": 2}).json()
    assert len(ev["items"]) == 2 and ev["total"] == 16
    assert client.get(f"/api/cases/{C}/timeline", params={"bucket": "week"}).status_code == 400


# ---------------------------------------------------- keywords & tags
def test_keyword_lists(env):
    client, *_ = env
    r = client.post(f"/api/cases/{C}/keyword-lists", json={
        "name": "Drugs", "terms": "cocaine\n# comment\n\n/cas[hk]/\ncase:\"Invoice\"\nshipment\ncocaine"})
    assert r.status_code == 200, r.text
    lst = r.json()
    assert [t["term"] for t in lst["terms"]] == ["cocaine", "cas[hk]", "Invoice", "shipment"]
    assert lst["terms"][1]["is_regex"] and lst["terms"][2]["case_sensitive"]
    j = wait_job(client, C, lst["job_id"])
    assert j["status"] == "done", j
    lists = client.get(f"/api/cases/{C}/keyword-lists").json()
    terms = {t["term"]: t for t in lists[0]["terms"]}
    assert terms["cocaine"]["items"] == 2 and terms["shipment"]["items"] == 3
    assert terms["Invoice"]["items"] >= 2 and lists[0]["last_run"]
    lid = lists[0]["id"]
    r = search(client, filters={"keyword_list": [lid]}, sort={"field": "hits", "dir": "desc"})
    assert r["items"][0]["hit_count"] >= r["items"][-1]["hit_count"] and 5 in ids(r)
    d = client.get(f"/api/cases/{C}/items/5").json()
    assert {h["term"] for h in d["keyword_hits"]} >= {"cocaine", "shipment"} and d["keyword_hits"][0]["list_name"] == "Drugs"
    m = client.get(f"/api/cases/{C}/keyword-matrix", params={"list_id": lid}).json()
    assert len(m["cells"]) == 4 and len(m["cells"][0]) == len(m["columns"]) and "PDF" in m["columns"]
    assert m["cells"][0][m["columns"].index("PDF")] == 2 and m["row_totals"][0] == 2
    ov = client.get(f"/api/cases/{C}/overview").json()
    assert any("Keyword list 'Drugs' hit" in i["title"] for i in ov["insights"])
    r = client.put(f"/api/cases/{C}/keyword-lists/{lid}", json={"name": "Drugs2", "terms": "tuesday"})
    wait_job(client, C, r.json()["job_id"])
    lists = client.get(f"/api/cases/{C}/keyword-lists").json()
    assert lists[0]["name"] == "Drugs2" and lists[0]["items"] == 1
    j = client.post(f"/api/cases/{C}/keyword-lists/{lid}/run").json()
    assert wait_job(client, C, j["job_id"])["status"] == "done"
    assert client.post(f"/api/cases/{C}/keyword-lists", json={"name": "Bad", "terms": "/[/"}).status_code == 400
    assert client.post(f"/api/cases/{C}/keyword-lists", json={"name": "Empty", "terms": "\n"}).status_code == 400
    assert client.delete(f"/api/cases/{C}/keyword-lists/{lid}").json() == {"ok": True}
    assert client.get(f"/api/cases/{C}/keyword-lists").json() == []
    assert client.delete(f"/api/cases/{C}/keyword-lists/{lid}").status_code == 404


def test_tags_saved_searches(env):
    client, *_ = env
    t = client.post(f"/api/cases/{C}/tags", json={"name": "Relevant", "color": "#f00"}).json()
    assert t["count"] == 0 and t["color"] == "#f00"
    assert client.post(f"/api/cases/{C}/tags", json={"name": "relevant"}).json()["id"] == t["id"]
    r = client.post(f"/api/cases/{C}/tag-items", json={"tag_id": t["id"], "item_ids": [5, 999], "include_family": True,
                                                       "note": "key doc"}).json()
    assert r["tagged"] == 2 and r["batch_id"]  # 5 + its family parent email 4 (an undoable tag batch)
    assert client.post(f"/api/cases/{C}/tag-items", json={"tag_id": t["id"], "item_ids": [5]}).json() == \
        {"tagged": 0, "batch_id": None}
    assert ids(search(client, filters={"tag": [t["id"]]})) == [4, 5]
    assert ids(search(client, q="tag:relevant")) == [4, 5]
    res = search(client, q="tag:Relevant")
    assert res["items"][0]["tags"][0]["name"] == "Relevant" and res["facets"]["tag"][0]["count"] == 2
    assert client.get(f"/api/cases/{C}/tags").json()[0]["count"] == 2
    assert client.post(f"/api/cases/{C}/untag-items", json={"tag_id": t["id"], "item_ids": [4]}).json()["untagged"] == 1
    assert client.post(f"/api/cases/{C}/tag-items", json={"tag_id": 77, "item_ids": [4]}).status_code == 404
    s = client.post(f"/api/cases/{C}/saved-searches", json={"name": "Coke", "query": {"q": "cocaine"}}).json()
    assert s["query"] == {"q": "cocaine"}
    assert client.get(f"/api/cases/{C}/saved-searches").json()[0]["name"] == "Coke"
    assert client.delete(f"/api/cases/{C}/saved-searches/{s['id']}").json() == {"ok": True}
    assert client.delete(f"/api/cases/{C}/saved-searches/{s['id']}").status_code == 404
    rep = client.post(f"/api/cases/{C}/report", json={"tag_id": t["id"], "title": "Interim <report>"})
    assert rep.headers["content-type"].startswith("text/html")
    assert "Interim &lt;report&gt;" in rep.text and "invoice.pdf" in rep.text and "Laptop" in rep.text
    assert client.delete(f"/api/cases/{C}/tags/{t['id']}").json() == {"ok": True}
    assert client.get(f"/api/cases/{C}/tags").json() == []


# ------------------------------------------------------ jobs / export / audit
def test_verify_export_audit(env):
    client, path, app = env
    j = client.post(f"/api/cases/{C}/verify").json()
    res = wait_job(client, C, j["job_id"])
    assert res["status"] == "done" and res["result"]["checked"] == 6 and res["result"]["failed"] == []
    tag = client.post(f"/api/cases/{C}/tags", json={"name": "Export"}).json()
    client.post(f"/api/cases/{C}/tag-items", json={"tag_id": tag["id"], "item_ids": [5]})
    j = client.post(f"/api/cases/{C}/export", json={"search": {"q": "invoice ext:pdf"}, "item_ids": [7, 9],
                                                    "include_natives": True, "format": "zip"}).json()
    res = wait_job(client, C, j["job_id"])
    assert res["status"] == "done", res
    assert res["result"]["count"] == 4
    z = client.get(f"/api/cases/{C}/exports/{res['result']['file']}")
    assert z.status_code == 200
    zf = zipfile.ZipFile(io.BytesIO(z.content))
    names = set(zf.namelist())
    assert {"items.csv", "manifest.json", "report.html", "natives/5_invoice.pdf", "natives/6_copy-of-invoice.pdf",
            "natives/7_notes.txt"} <= names
    assert not any(n.startswith("natives/9_") for n in names)  # no content available -> listed in CSV only
    man = json.loads(zf.read("manifest.json"))
    for n, meta in man["files"].items():
        assert hashlib.sha256(zf.read(n)).hexdigest() == meta["sha256"]
    assert man["files"]["natives/5_invoice.pdf"]["sha256"] == man["files"]["natives/5_invoice.pdf"]["item_sha256"]
    csv_text = zf.read("items.csv").decode("utf-8-sig")
    assert csv_text.splitlines()[0].startswith("id,vpath,name") and "Export" in csv_text
    j = client.post(f"/api/cases/{C}/export", json={"tag_id": tag["id"], "include_natives": False,
                                                    "include_family": True}).json()
    res = wait_job(client, C, j["job_id"])
    assert res["result"]["count"] == 2
    assert client.post(f"/api/cases/{C}/export", json={"include_natives": True}).status_code == 400
    assert client.get(f"/api/cases/{C}/exports/..%2Fcase.db").status_code == 404
    assert client.get(f"/api/cases/{C}/exports/nope.zip").status_code == 404
    jobs = client.get(f"/api/cases/{C}/jobs").json()
    assert [x["kind"] for x in jobs[:3]] == ["export", "export", "verify"]
    assert jobs[0]["finished_at"].endswith("Z")
    assert client.get(f"/api/cases/{C}/jobs/999").status_code == 404
    search(client, q="audited query")
    app.state.ca.audit_flush()
    a = client.get(f"/api/cases/{C}/audit", params={"page_size": 500}).json()
    acts = [x["action"] for x in a["items"]]
    for act in ("case.create", "verify", "export", "tag.add", "search", "export.download"):
        assert act in acts, act
    s = next(x for x in a["items"] if x["action"] == "search")
    assert s["detail"] == {"q": "audited query"}


def test_cancel_job(env):
    client, path, _ = env
    c = Case(path)
    jid = c.job_create("ingest", {"evidence_id": 1})
    c.close()
    j = client.post(f"/api/cases/{C}/jobs/{jid}/cancel").json()
    assert j["status"] == "cancelled"
    assert client.get(f"/api/cases/{C}").json()["running_jobs"] == []


def test_evidence_add(env, monkeypatch, tmp_path):
    client, path, _ = env
    assert client.post(f"/api/cases/{C}/evidence", json={"path": str(tmp_path / "missing")}).status_code == 400
    pytest.importorskip("analyser.ingest", reason="ingest not available")
    import analyser.ingest as ingest
    if not hasattr(ingest, "add_evidence"):
        pytest.skip("ingest.add_evidence not implemented yet")
    from analyser.api.routes import cases as cases_mod
    spawned = []
    monkeypatch.setattr(cases_mod, "spawn_ingest", lambda p, j: spawned.append((p, j)) or 4242)
    src = tmp_path / "ev2"
    src.mkdir()
    (src / "a.txt").write_text("hello")
    r = client.post(f"/api/cases/{C}/evidence", json={"path": str(src), "custodian": "Carol"})
    assert r.status_code == 200, r.text
    assert spawned and spawned[0][1] == r.json()["job_id"]


# --------------------------------------------------------------- misc
def test_static_and_errors(env):
    client, *_ = env
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    r = client.get("/some/spa/route")
    assert r.status_code == 200
    r = client.get("/api/nope")
    assert r.status_code == 404 and r.json()["detail"].startswith("Unknown API")
    r = client.post(f"/api/cases/{C}/search", content=b"not json", headers={"content-type": "application/json"})
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    r = client.get(f"/api/cases/{C}/items/abc")
    assert r.status_code == 422 and isinstance(r.json()["detail"], str)
    r = client.options("/api/cases", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"})
    assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"


# ---------------------------------------------------------- performance
WORDS = ("invoice payment cash deposit shipment cocaine meeting tuesday friday bank transfer report draft contract "
         "phone call address police money wallet bitcoin account password secret package delivery port truck "
         "container harbour customs border flight hotel booking receipt order").split()
CATS = ["Email", "Chat", "PDF", "Word Processing", "Spreadsheet", "Picture", "Text", "Web History", "Archive", "Video"]
EXTS = {"Email": "eml", "Chat": "db", "PDF": "pdf", "Word Processing": "docx", "Spreadsheet": "xlsx",
        "Picture": "jpg", "Text": "txt", "Web History": "sqlite", "Archive": "zip", "Video": "mp4"}


def build_big_case(workspace: str, n: int = 100_000) -> str:
    case = Case.create(workspace, "Big Case")
    db = case.db
    rnd = random.Random(42)
    custs = [case.custodian_id(x) for x in ("Alice", "Bob", "Carol", "Dave")]
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1,'Big','/nonexistent',?, 'done')",
               (T0,))
    db.execute("INSERT INTO items(id, evidence_id, vpath, name, is_dir, category) VALUES (1,1,'ev1:/','Big',1,'Folder')")
    items, fts, hits = [], [], []
    for i in range(2, n + 2):
        cat = rnd.choice(CATS)
        ext = EXTS[cat]
        name = f"{rnd.choice(WORDS)}_{i}.{ext}"
        t = T0 - rnd.randint(0, 4 * 365 * 86400)
        items.append((i, 1, 1, rnd.choice(custs), f"ev1:/d{i % 100}/{name}", name, ext, rnd.randint(10, 50_000_000),
                      cat, t, t if rnd.random() < .5 else None, rnd.random() < .1, "ok" if rnd.random() < .98 else "encrypted"))
        fts.append((i, name, " ".join(rnd.choice(WORDS) for _ in range(rnd.randint(20, 120))), ""))
        if rnd.random() < .2:
            hits.append((rnd.randint(1, 50), i, 1))
    db.executemany("INSERT INTO items(id, evidence_id, parent_id, custodian_id, vpath, name, ext, size, category, mtime,"
                   " doc_time, is_duplicate, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", items)
    db.executemany("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)", fts)
    db.executemany("INSERT INTO entities(id, type, value) VALUES (?,?,?)",
                   [(k, rnd.choice(["email", "phone", "url"]), f"v{k}") for k in range(1, 51)])
    db.executemany("INSERT OR IGNORE INTO entity_hits(entity_id, item_id, count) VALUES (?,?,?)", hits)
    db.commit()
    db.execute("ANALYZE")
    db.commit()
    p = case.path
    case.close()
    return p


def test_search_performance(tmp_path, capsys):
    ws = str(tmp_path / "ws")
    build_big_case(ws)
    app = create_app(ws)
    with TestClient(app) as client:
        client.post("/api/cases/Big-Case/search", json={"q": "warmup"})
        timings = {}
        for label, body in [
            ("match-all+facets", {}),
            ("common term+facets", {"q": "cocaine"}),
            ("two terms+facets", {"q": "cash deposit"}),
            ("phrase+filter+facets", {"q": '"bank transfer"', "filters": {"category": ["Email", "PDF"]}}),
            ("prefix+shortcuts", {"q": "transf* ext:pdf dup:no size>1mb"}),
            ("sorted by name", {"q": "invoice", "sort": {"field": "name", "dir": "asc"}}),
        ]:
            runs = []
            for _ in range(3):
                t = time.perf_counter()
                r = client.post("/api/cases/Big-Case/search", json=body)
                runs.append((time.perf_counter() - t) * 1000)
                assert r.status_code == 200 and "query_error" not in r.json(), r.text
            timings[label] = (round(runs[0], 1), round(min(runs[1:]), 1), r.json()["total"])
        with capsys.disabled():
            print("\nSearch latency on 100k items (end-to-end HTTP; cold = facets computed, warm = facet cache):")
            for k, (cold, warm, total) in timings.items():
                print(f"  {k:28s} cold {cold:7.1f} ms   warm {warm:7.1f} ms   ({total} hits)")
        for k, (cold, _, _) in timings.items():
            assert cold < 1000, (k, cold)


def test_spa_static(env, tmp_path, monkeypatch):
    client, *_ = env
    import analyser.api.app as app_mod
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<html>SPA</html>")
    (static / "assets" / "app.js").write_text("console.log(1)")
    monkeypatch.setattr(app_mod, "STATIC_DIR", str(static))
    assert client.get("/").text == "<html>SPA</html>"
    assert client.get("/search/deep/link").text == "<html>SPA</html>"
    r = client.get("/assets/app.js")
    assert r.text == "console.log(1)" and "immutable" in r.headers["cache-control"]
    assert client.get("/assets/missing.js").status_code == 404
    assert client.get("/assets/..%2F..%2Fsecret").status_code == 404
    assert client.get("/api/health").json()["ok"] is True


def test_identity_resolution(env):
    client, path, _ = env
    con = sqlite3.connect(os.path.join(path, "case.db"))
    con.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data) VALUES "
                "(10, 11, 'contact', 'Contacts', NULL, 'Carol Singer', ?)",
                (json.dumps({"name": "Carol Singer", "phones": ["+44 7700 900123"], "emails": ["carol@y.test"]}),))
    con.executemany("INSERT INTO comms(item_id, artifact_id, channel, sender, recipient, ts) VALUES (?,?,?,?,?,?)", [
        (11, None, "chat", "Carol Singer", "Bob Builder", T0 + 5000),     # chat display names
        (11, None, "sms", "+447700900123", "bob builder", T0 + 6000),     # phone + differently-cased name
    ])
    con.commit()
    con.close()
    g = client.get(f"/api/cases/{C}/graph").json()
    nodes = {n["id"]: n for n in g["nodes"]}
    assert "Bob Builder" not in nodes and "Carol Singer" not in nodes and "+447700900123" not in nodes
    bob, carol = nodes["bob@x.test"], nodes["carol@y.test"]
    assert bob["label"] == "Bob Builder" and "Bob Builder" in bob["aliases"]
    assert {"Carol Singer", "+447700900123"} <= set(carol["aliases"]) and carol["label"] == "Carol Singer"
    assert carol["count"] == 3
    e = next(e for e in g["edges"] if {e["source"], e["target"]} == {"bob@x.test", "carol@y.test"})
    assert e["weight"] == 3 and e["channels"] == ["chat", "email", "sms"]
    # messages accept canonical id or any alias
    m1 = client.get(f"/api/cases/{C}/graph/messages", params={"a": "Bob Builder", "b": "+44 7700 900123"}).json()
    m2 = client.get(f"/api/cases/{C}/graph/messages", params={"a": "bob@x.test", "b": "carol@y.test"}).json()
    assert m1["total"] == m2["total"] == 3
    f = client.get(f"/api/cases/{C}/graph", params={"focus": "Carol Singer"}).json()
    assert f["nodes"][0]["id"] in ("carol@y.test", "bob@x.test") and {n["id"] for n in f["nodes"]} >= {"carol@y.test"}
    ov = client.get(f"/api/cases/{C}/overview").json()
    assert next(s for s in ov["top_senders"] if s["address"] == "bob@x.test")["name"] == "Bob Builder"
    assert any(i["title"].startswith("Most active pair: Bob Builder ↔ Carol Singer (3") or
               i["title"].startswith("Most active pair: Carol Singer ↔ Bob Builder (3") for i in ov["insights"])


def test_recover_interrupted_jobs(tmp_path):
    ws = str(tmp_path / "ws")
    path = build_case(ws, str(tmp_path / "src"))
    con = sqlite3.connect(os.path.join(path, "case.db"))
    me = os.getpid()
    con.executemany("INSERT INTO jobs(id, kind, status, pid, params) VALUES (?,?,?,?,?)", [
        (101, "verify", "running", me, "{}"),                        # thread job of a previous server (same pid)
        (102, "ingest", "running", 2 ** 22 + 12345, '{"evidence_id": 1}'),  # dead ingest process
        (103, "ingest", "running", me, '{"evidence_id": 1}'),        # live process -> untouched
        (104, "export", "running", None, "{}"),                      # never recorded a pid
        (105, "keywords", "done", None, "{}"),
    ])
    con.commit()
    con.close()
    with TestClient(create_app(ws)) as client:
        jobs = {j["id"]: j for j in client.get(f"/api/cases/{C}/jobs").json()}
    assert jobs[101]["status"] == jobs[102]["status"] == jobs[104]["status"] == "failed"
    assert jobs[101]["message"] == "interrupted (server restarted)" and jobs[101]["finished_at"]
    assert jobs[103]["status"] == "running" and jobs[105]["status"] == "done"
