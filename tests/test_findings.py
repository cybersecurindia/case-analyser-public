"""Findings (examiner bookmarks) and linked data — docs/FEATURES_B1.md §1/§2.

The case is built from the demo dataset through the real ingest CLI (separate processes, OCR off) once per test
session and copied for each test module, so tests may write to it freely.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import TOOL_VERSION

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASSWORD = "Harbour2024!"
FOLDERS = [("Custodian_A_Ravi_Mehta", "Ravi Mehta"), ("Custodian_B_Laura_Finch", "Laura Finch"),
           ("Phone_Extraction_Sam_Okoro", "Sam Okoro"), ("Seized_USB_Drive", "Ravi Mehta")]
H = {"X-Examiner": "Examiner QA"}
ITEM_PROV_KEYS = {"item_id", "vpath", "name", "size", "md5", "sha1", "sha256", "mime", "category", "evidence",
                  "custodian", "times", "captured_at", "tool_version"}
IBAN_DE28 = "DE28999888770123456789"


def _cli(*args, env=None, timeout=900):
    p = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True,
                       timeout=timeout, env=env)
    assert p.returncode == 0, f"analyser {' '.join(args)} failed:\n{p.stdout[-3000:]}\n{p.stderr[-5000:]}"
    return p.stdout


def demo_workspace(tmp_path_factory) -> tuple[str, str]:
    """Demo dataset -> case via the real ingest pipeline (built once per session, cached on disk).
    Returns (workspace, case_id) of a private copy."""
    base = tmp_path_factory.getbasetemp() / "findings_demo_case"
    ready = base / "ready.json"
    if not ready.exists():
        if base.exists():
            shutil.rmtree(base)
        base.mkdir(parents=True)
        src, ws = base / "demo_data", base / "cases"
        from demo.make_demo_data import generate
        generate(str(src))
        env = dict(os.environ, ANALYSER_DATA_DIR=str(base / "data"))   # empty hash-set library
        cid = _cli("create-case", "--workspace", str(ws), "--name", "Operation Silver Harbour", "--examiner", "QA",
                   env=env).strip().splitlines()[-1].strip()
        for folder, cust in FOLDERS:
            _cli("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src / folder), "--custodian", cust,
                 "--password", PASSWORD, "--no-ocr", env=env)
        ready.write_text(json.dumps({"case": cid}))
    cid = json.loads(ready.read_text())["case"]
    dst = tmp_path_factory.mktemp("ws")
    shutil.copytree(base / "cases", dst / "cases")
    return str(dst / "cases"), cid


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws, cid = demo_workspace(tmp_path_factory)
    db = sqlite3.connect(f"file:{os.path.join(ws, cid + '.case', 'case.db')}?mode=ro", uri=True,
                         check_same_thread=False)
    db.row_factory = sqlite3.Row
    with TestClient(create_app(ws)) as client:
        yield {"client": client, "c": cid, "db": db, "ws": ws}
    db.close()


# ------------------------------------------------------------------ helpers
def api(env, method, path, expect=200, **kw):
    kw.setdefault("headers", H)
    r = env["client"].request(method, f"/api/cases/{env['c']}{path}", **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text[:800])
    return r.json()


def one(env, sql, *p):
    r = env["db"].execute(sql, p).fetchone()
    return r[0] if r is not None else None


def create(env, target, **kw):
    return api(env, "POST", "/findings", json={"target": target, **kw})


def audit_rows(env, target=None, action=None):
    w, p = [], []
    if target:
        w.append("target = ?")
        p.append(target)
    if action:
        w.append("action = ?")
        p.append(action)
    rows = env["db"].execute("SELECT action, actor, target, detail FROM audit" + (" WHERE " + " AND ".join(w)
                             if w else "") + " ORDER BY id", p).fetchall()
    return [{"action": r[0], "actor": r[1], "target": r[2], "detail": json.loads(r[3]) if r[3] else None}
            for r in rows]


def links_of(f, kind=None):
    return [x for x in f["links"] if kind is None or x["kind"] == kind]


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def u16(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def email_id(env, subject):
    return one(env, "SELECT item_id FROM emails WHERE subject = ? ORDER BY item_id LIMIT 1", subject)


def entity_id(env, value):
    return one(env, "SELECT id FROM entities WHERE value = ?", value)


def chat_artifact(env, text_like):
    return env["db"].execute("SELECT id, item_id, ts, data, locator FROM artifacts WHERE type='chat.message' AND "
                             "title LIKE ? ORDER BY id LIMIT 1", (f"%{text_like}%",)).fetchone()


def chat_order(env, item_id, chat):
    return [r[0] for r in env["db"].execute(
        "SELECT id FROM artifacts WHERE item_id=? AND type='chat.message' AND json_extract(data,'$.chat') IS ? "
        "ORDER BY ts IS NULL, ts, id", (item_id, chat))]


# ================================================================== folders
def test_folders_crud_tree_and_audit(env):
    a = api(env, "POST", "/findings/folders", json={"name": "T1 Payments", "description": "money flow"})
    assert a == {"id": a["id"], "parent_id": None, "name": "T1 Payments", "description": "money flow",
                 "position": a["position"], "count": 0}
    b = api(env, "POST", "/findings/folders", json={"name": "T1 Banks", "parent_id": a["id"]})
    c = api(env, "POST", "/findings/folders", json={"name": "T1 Crypto", "parent_id": a["id"]})
    assert (b["position"], c["position"]) == (0, 1)
    rec = audit_rows(env, f"finding_folder:{a['id']}", "finding.folder.create")
    assert rec and rec[0]["actor"] == "Examiner QA" and rec[0]["detail"]["name"] == "T1 Payments"

    # validation
    api(env, "POST", "/findings/folders", 400, json={"name": "  "})
    api(env, "POST", "/findings/folders", 400, json={})
    api(env, "POST", "/findings/folders", 409, json={"name": "t1 banks", "parent_id": a["id"]})
    api(env, "POST", "/findings/folders", 404, json={"name": "x", "parent_id": 999999})
    api(env, "PUT", f"/findings/folders/{a['id']}", 400, json={"parent_id": b["id"]})   # into own descendant
    api(env, "PUT", f"/findings/folders/{a['id']}", 400, json={"parent_id": a["id"]})
    api(env, "PUT", "/findings/folders/999999", 404, json={"name": "x"})

    # rename + reposition (crypto first) is audited with before/after
    r = api(env, "PUT", f"/findings/folders/{c['id']}", json={"name": "T1 Crypto wallets", "position": 0})
    assert r["name"] == "T1 Crypto wallets" and r["position"] == 0
    rec = audit_rows(env, f"finding_folder:{c['id']}", "finding.folder.update")[-1]["detail"]
    assert rec["before"] == {"name": "T1 Crypto", "position": 1} and rec["after"] == {"name": "T1 Crypto wallets",
                                                                                       "position": 0}
    tree = api(env, "GET", "/findings/folders")
    ids = [f["id"] for f in tree]
    assert ids.index(a["id"]) < ids.index(c["id"]) < ids.index(b["id"])
    assert all(set(f) == {"id", "parent_id", "name", "description", "position", "count"} for f in tree)


def test_folder_delete_moves_findings_to_unfiled(env):
    p = api(env, "POST", "/findings/folders", json={"name": "T2 Parent"})
    q = api(env, "POST", "/findings/folders", json={"name": "T2 Child", "parent_id": p["id"]})
    iid = email_id(env, "Invoice BRC-2024-011")
    f1 = create(env, {"kind": "item", "item_id": iid}, folder_id=p["id"])
    f2 = create(env, {"kind": "item", "item_id": iid}, folder_id=q["id"])
    unfiled_before = api(env, "GET", "/findings", params={"folder_id": "unfiled"})["total"]
    r = api(env, "DELETE", f"/findings/folders/{p['id']}")
    assert sorted(r["deleted_folders"]) == sorted([p["id"], q["id"]]) and r["moved_findings"] == [f1["id"], f2["id"]]
    assert not [f for f in api(env, "GET", "/findings/folders") if f["id"] in (p["id"], q["id"])]
    for f in (f1, f2):
        g = api(env, "GET", f"/findings/{f['id']}")
        assert g["folder_id"] is None
    unf = api(env, "GET", "/findings", params={"folder_id": "unfiled"})
    assert unf["total"] == unfiled_before + 2
    assert [x["id"] for x in unf["items"]][-2:] == [f1["id"], f2["id"]]     # appended in tree order
    rec = audit_rows(env, f"finding_folder:{p['id']}", "finding.folder.delete")[-1]["detail"]
    assert {x["id"] for x in rec["deleted_folders"]} == {p["id"], q["id"]}
    assert rec["moved_to_unfiled"] == [{"id": f1["id"], "from_folder_id": p["id"]},
                                       {"id": f2["id"], "from_folder_id": q["id"]}]
    api(env, "DELETE", f"/findings/folders/{p['id']}", 404)


# ================================================================== item finding + auto links
def test_item_finding_provenance_links_and_audit(env):
    iid = email_id(env, "Invoice BRC-2024-011")
    t0 = time.perf_counter()
    f = create(env, {"kind": "item", "item_id": iid}, significance="key", comment="Invoice naming the DE28 account")
    assert time.perf_counter() - t0 < 2.0
    row = env["db"].execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
    assert f["target_kind"] == "item" and f["item_id"] == iid and f["artifact_id"] is None and f["entity_id"] is None
    assert f["title"] == row["name"] and f["significance"] == "key" and f["created_by"] == "Examiner QA"
    assert f["item"]["id"] == iid and f["excerpt"] is None

    # provenance snapshot: exact keys and values from the case database
    p = f["provenance"]
    assert set(p) == ITEM_PROV_KEYS
    for k in ("vpath", "name", "size", "md5", "sha1", "sha256", "mime", "category"):
        assert p[k] == row[k], k
    ev = env["db"].execute("SELECT id, label, source_root, manifest_sha256 FROM evidence WHERE id=?",
                           (row["evidence_id"],)).fetchone()
    assert p["evidence"] == {"id": ev[0], "label": ev[1], "source_root": ev[2], "manifest_sha256": ev[3]}
    assert p["evidence"]["manifest_sha256"] and len(p["evidence"]["manifest_sha256"]) == 64
    assert p["custodian"] == "Ravi Mehta" and p["tool_version"] == TOOL_VERSION
    assert set(p["times"]) == {"mtime", "ctime", "atime", "doc_time", "sent_at"} and p["times"]["sent_at"]
    assert p["captured_at"] == f["created_at"]

    kinds = [x["kind"] for x in f["links"]]
    order = ["family", "thread", "conversation", "participant", "identifier", "connected", "duplicate",
             "near_duplicate"]
    assert kinds == sorted(kinds, key=order.index), "links are ordered by kind"
    assert all(x["source"] == "auto" and x["included"] is True for x in f["links"])

    # family: the attached invoice PDF
    att = [r[0] for r in env["db"].execute("SELECT id FROM items WHERE parent_id=?", (iid,))]
    fam = links_of(f, "family")
    assert att and {x["item_id"] for x in fam} >= set(att)
    assert any(x["label"].startswith("Attachment: ") for x in fam)
    assert all(x.get("item") and x["item"]["id"] == x["item_id"] for x in fam)

    # thread: every other message of the e-mail thread
    tid = one(env, "SELECT thread_id FROM emails WHERE item_id=?", iid)
    others = {r[0] for r in env["db"].execute("SELECT item_id FROM emails WHERE thread_id=? AND item_id<>?",
                                              (tid, iid))}
    assert others and {x["item_id"] for x in links_of(f, "thread")} == others

    # participants: sender address + display name, recipient, and identity-merged phone with the rule stated
    part = links_of(f, "participant")
    frm = one(env, "SELECT from_addr FROM emails WHERE item_id=?", iid)
    assert any(x["label"].startswith("From: ") and frm in x["label"] and x["entity"]["value"] == frm for x in part)
    phone = entity_id(env, "+447700900311")
    merged = [x for x in part if x["entity_id"] == phone]
    assert merged and "same person as ravi.mehta@meridianspares.test" in merged[0]["label"]
    assert "contact card" in merged[0]["label"]

    # identifier: IBAN with truthful spread label
    de28 = entity_id(env, IBAN_DE28)
    n, k = env["db"].execute("SELECT COUNT(*), COUNT(DISTINCT i.custodian_id) FROM entity_hits h JOIN items i "
                             "ON i.id=h.item_id WHERE h.entity_id=? AND h.item_id<>?", (de28, iid)).fetchone()
    idl = [x for x in links_of(f, "identifier") if x["entity_id"] == de28]
    assert idl and idl[0]["label"] == f"IBAN DE28 9998 8877 0123 4567 89 — also in {n} items ({k} custodians)"
    assert k >= 2

    # connected: items sharing strong identifiers, ranked by number shared (non-increasing)
    con = links_of(f, "connected")
    assert 0 < len(con) <= 50
    strong = [r[0] for r in env["db"].execute(
        "SELECT h.entity_id FROM entity_hits h JOIN entities e ON e.id=h.entity_id WHERE h.item_id=? AND "
        "e.type IN ('iban','card','btc','eth','phone','email')", (iid,))]
    shared = [one(env, f"SELECT COUNT(*) FROM entity_hits WHERE item_id=? AND entity_id IN "
                       f"({','.join('?' * len(strong))})", x["item_id"], *strong) for x in con]
    assert all(s >= 1 for s in shared) and shared == sorted(shared, reverse=True)
    assert all(x["label"].startswith("Shares ") for x in con)
    linked_items = [x["item_id"] for x in f["links"] if x["item_id"]]
    assert len(linked_items) == len(set(linked_items)), "an item is linked once per finding"
    assert iid not in linked_items

    rec = audit_rows(env, f"finding:{f['id']}", "finding.create")
    assert len(rec) == 1 and rec[0]["actor"] == "Examiner QA"
    d = rec[0]["detail"]
    assert d["id"] == f["id"] and d["item_id"] == iid and d["target_kind"] == "item"
    assert d["item_sha256"] == row["sha256"] and sum(d["auto_links"].values()) == len(f["links"])
    assert d["comment_sha256"] == sha("Invoice naming the DE28 account".encode())


def test_family_chain_for_nested_attachment(env):
    # Audit_Notes docx inside a zip attached to an e-mail
    iid, parent, fam = env["db"].execute(
        "SELECT i.id, i.parent_id, i.family_id FROM items i JOIN items z ON z.id = i.parent_id "
        "WHERE i.name='Audit_Notes_Q4_2023.docx' AND i.archive_depth=2 AND z.is_container=1 ORDER BY i.id LIMIT 1"
    ).fetchone()
    f = create(env, {"kind": "item", "item_id": iid})
    fam_links = links_of(f, "family")
    by_item = {x["item_id"]: x["label"] for x in fam_links}
    assert by_item[parent].startswith("Parent container: ")
    assert by_item[fam].startswith("Enclosing e-mail: ")
    labels = [x["label"] for x in fam_links]
    assert labels.index(by_item[parent]) < labels.index(by_item[fam])          # nearest ancestor first
    sib = [r[0] for r in env["db"].execute("SELECT id FROM items WHERE parent_id=? AND id<>?", (parent, iid))]
    assert sib and all(by_item[s].startswith("Sibling item: ") for s in sib)


def test_duplicate_and_near_duplicate_links(env):
    db = env["db"]
    dup = db.execute("SELECT sha256, MIN(id) FROM items WHERE is_dir=0 AND size>0 AND sha256 IS NOT NULL "
                     "GROUP BY sha256 HAVING COUNT(*) > 1 ORDER BY COUNT(*) DESC, sha256 LIMIT 1").fetchone()
    f = create(env, {"kind": "item", "item_id": dup[1]})
    copies = {r[0] for r in db.execute("SELECT id FROM items WHERE sha256=? AND id<>? AND is_dir=0", dup)}
    got = {x["item_id"] for x in links_of(f, "duplicate")}
    assert copies and copies <= got
    assert all("same SHA-256" in x["label"] for x in links_of(f, "duplicate") if x["item_id"] in copies)

    mh = db.execute("SELECT e.item_id FROM emails e WHERE e.msg_hash IN (SELECT msg_hash FROM emails GROUP BY msg_hash "
                    "HAVING COUNT(DISTINCT item_id) > 1) ORDER BY e.item_id LIMIT 1").fetchone()[0]
    f = create(env, {"kind": "item", "item_id": mh})
    same_msg = {r[0] for r in db.execute("SELECT item_id FROM emails WHERE msg_hash=(SELECT msg_hash FROM emails "
                                         "WHERE item_id=?) AND item_id<>?", (mh, mh))}
    assert same_msg <= {x["item_id"] for x in links_of(f, "duplicate")}

    nd = db.execute("SELECT near_dup_group, MIN(id) FROM items WHERE near_dup_group IS NOT NULL GROUP BY "
                    "near_dup_group HAVING COUNT(DISTINCT sha256) > 1 ORDER BY near_dup_group LIMIT 1").fetchone()
    f = create(env, {"kind": "item", "item_id": nd[1]})
    near = {r[0] for r in db.execute("SELECT id FROM items WHERE near_dup_group=? AND id<>? AND (sha256 IS NOT "
                                     "(SELECT sha256 FROM items WHERE id=?))", (nd[0], nd[1], nd[1]))}
    assert near and near <= {x["item_id"] for x in links_of(f, "near_duplicate")}
    assert all(x["label"].startswith("Near-duplicate") for x in links_of(f, "near_duplicate"))


# ================================================================== excerpts
def test_text_excerpt_utf16_offsets_hash_and_identifiers(env):
    art = chat_artifact(env, "Pay balance to the German account")
    iid = art["item_id"]
    text = api(env, "GET", f"/items/{iid}/text")["text"]
    phrase = "Pay balance to the German account DE28 9998 8877 0123 4567 89"
    i = text.index(phrase)
    assert any(ord(ch) > 0xFFFF for ch in text[:i]), "fixture must contain a non-BMP character before the phrase"
    start = u16(text[:i])                   # what a browser (UTF-16 JS string) reports
    assert start != i
    end = start + u16(phrase)
    f = create(env, {"kind": "excerpt", "item_id": iid, "excerpt": {"type": "text", "start": start, "end": end}})
    ex = f["excerpt"]
    assert ex["type"] == "text" and (ex["start"], ex["end"]) == (start, end) and ex["text"] == phrase
    assert ex["sha256"] == sha(phrase.encode("utf-8"))
    assert ex["source_text_sha256"] == sha(text.encode("utf-8"))
    p = f["provenance"]
    assert set(p) == ITEM_PROV_KEYS | {"locator", "excerpt_sha256"} and p["excerpt_sha256"] == ex["sha256"]
    assert f"{start}–{end}" in p["locator"]
    assert f["title"] == phrase                       # < 80 characters: the excerpt itself
    # identifiers come from the excerpt only (the IBAN), and drive "connected"
    assert [x["entity_id"] for x in links_of(f, "identifier")] == [entity_id(env, IBAN_DE28)]
    assert all("IBAN DE28" in x["label"] for x in links_of(f, "connected"))
    rec = audit_rows(env, f"finding:{f['id']}", "finding.create")[0]["detail"]
    assert rec["excerpt_sha256"] == ex["sha256"] and rec["excerpt"]["start"] == start and "text" not in rec["excerpt"]

    # long excerpt -> title = first 80 characters + ellipsis
    f2 = create(env, {"kind": "excerpt", "item_id": iid, "excerpt": {"type": "text", "start": 0, "end": 400}})
    exp = " ".join(f2["excerpt"]["text"].split())
    assert f2["title"] == exp[:80] + "…"

    # boundary validation
    sp = next(k for k, ch in enumerate(text) if ord(ch) > 0xFFFF)
    mid = u16(text[:sp]) + 1                           # inside the surrogate pair
    bad = [({"type": "text", "start": mid, "end": mid + 5}, 400, "surrogate"),
           ({"type": "text", "start": 5, "end": 5}, 400, "greater"),
           ({"type": "text", "start": -1, "end": 5}, 400, ">= 0"),
           ({"type": "text", "start": 0, "end": u16(text) + 1}, 400, "beyond"),
           ({"type": "text", "start": "0", "end": 5}, 400, "integer"),
           ({"type": "nope"}, 400, "excerpt.type")]
    for exc, code, msg in bad:
        r = api(env, "POST", "/findings", code, json={"target": {"kind": "excerpt", "item_id": iid, "excerpt": exc}})
        assert msg in r["detail"], (exc, r)


def test_chat_excerpt_contiguous_messages(env):
    art = chat_artifact(env, "Pay balance to the German account")
    iid, chat = art["item_id"], json.loads(art["data"])["chat"]
    order = chat_order(env, iid, chat)
    k = order.index(art["id"])
    sel = order[k - 1:k + 2]
    f = create(env, {"kind": "excerpt", "item_id": iid, "excerpt": {"type": "chat", "artifact_ids": sel[::-1]}})
    ex = f["excerpt"]
    assert ex["artifact_ids"] == sel and ex["chat"] == chat
    lines = []
    for aid in sel:
        r = env["db"].execute("SELECT ts, data FROM artifacts WHERE id=?", (aid,)).fetchone()
        d = json.loads(r[1])
        ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(r[0]))
        lines.append(f"[{ts}] {d['sender']}: {d['text']}")
    assert ex["text"] == "\n".join(lines) and ex["sha256"] == sha(ex["text"].encode("utf-8"))
    assert [m["artifact_id"] for m in ex["messages"]] == sel and all(m["locator"] for m in ex["messages"])
    assert f["provenance"]["excerpt_sha256"] == ex["sha256"] and "artifact ids" in f["provenance"]["locator"]
    conv = [x["artifact_id"] for x in links_of(f, "conversation")]
    lo, hi = order.index(sel[0]), order.index(sel[-1])
    assert conv == order[max(0, lo - 10):lo] + order[hi + 1:hi + 11]
    assert all(x.get("artifact") and x["artifact"]["type"] == "chat.message" for x in links_of(f, "conversation"))
    part = links_of(f, "participant")
    senders = {json.loads(one(env, "SELECT data FROM artifacts WHERE id=?", a))["sender"] for a in sel}
    assert {s for s in senders if any(x["label"] == f"Sender: {s}" or x["label"].startswith(f"Sender: {s} ")
                                      for x in part)} == senders
    # non-contiguous, other item, other type, unknown id
    r = api(env, "POST", "/findings", 400, json={"target": {"kind": "excerpt", "item_id": iid, "excerpt": {
        "type": "chat", "artifact_ids": [order[k - 1], order[k + 1]]}}})
    assert "contiguous" in r["detail"] and str(order[k]) in r["detail"]
    other = one(env, "SELECT id FROM artifacts WHERE type='chat.message' AND item_id<>? LIMIT 1", iid)
    r = api(env, "POST", "/findings", 400, json={"target": {"kind": "excerpt", "item_id": iid, "excerpt": {
        "type": "chat", "artifact_ids": [other]}}})
    assert "belongs to item" in r["detail"]
    web = one(env, "SELECT id FROM artifacts WHERE type<>'chat.message' LIMIT 1")
    wit = one(env, "SELECT item_id FROM artifacts WHERE id=?", web)
    r = api(env, "POST", "/findings", 400, json={"target": {"kind": "excerpt", "item_id": wit, "excerpt": {
        "type": "chat", "artifact_ids": [web]}}})
    assert "not a chat message" in r["detail"]
    api(env, "POST", "/findings", 404, json={"target": {"kind": "excerpt", "item_id": iid, "excerpt": {
        "type": "chat", "artifact_ids": [99999999]}}})
    api(env, "POST", "/findings", 400, json={"target": {"kind": "excerpt", "item_id": iid, "excerpt": {
        "type": "chat", "artifact_ids": []}}})


def test_hex_excerpt_bytes_from_case_store(env):
    iid = one(env, "SELECT id FROM items WHERE stored=1 AND is_dir=0 AND ext='pdf' AND size > 2048 ORDER BY id LIMIT 1")
    size = one(env, "SELECT size FROM items WHERE id=?", iid)
    native = env["client"].get(f"/api/cases/{env['c']}/items/{iid}/content", headers={"Range": "bytes=100-1123"})
    assert native.status_code == 206 and len(native.content) == 1024
    f = create(env, {"kind": "excerpt", "item_id": iid, "excerpt": {"type": "hex", "offset": 100, "length": 1024}})
    ex = f["excerpt"]
    assert ex == {"type": "hex", "offset": 100, "length": 1024, "sha256": sha(native.content),
                  "preview_hex": native.content[:256].hex()}
    assert f["provenance"]["excerpt_sha256"] == ex["sha256"] and "100–1123" in f["provenance"]["locator"]
    assert "0x64" in f["title"]
    for exc, code in [({"type": "hex", "offset": 0, "length": 1024 * 1024 + 1}, 400),
                      ({"type": "hex", "offset": 0, "length": 0}, 400),
                      ({"type": "hex", "offset": size - 10, "length": 11}, 400),
                      ({"type": "hex", "offset": -1, "length": 1}, 400)]:
        api(env, "POST", "/findings", code, json={"target": {"kind": "excerpt", "item_id": iid, "excerpt": exc}})
    d = one(env, "SELECT id FROM items WHERE is_dir=1 LIMIT 1")
    api(env, "POST", "/findings", 400, json={"target": {"kind": "excerpt", "item_id": d, "excerpt": {
        "type": "hex", "offset": 0, "length": 1}}})
    ns = one(env, "SELECT id FROM items WHERE is_dir=0 AND stored=0 AND size > 0 LIMIT 1")
    if ns is not None:
        api(env, "POST", "/findings", 409, json={"target": {"kind": "excerpt", "item_id": ns, "excerpt": {
            "type": "hex", "offset": 0, "length": 1}}})


# ================================================================== artifact / entity targets
def test_artifact_finding(env):
    art = chat_artifact(env, "Pay balance to the German account")
    f = create(env, {"kind": "artifact", "artifact_id": art["id"]})
    assert f["target_kind"] == "artifact" and f["artifact_id"] == art["id"] and f["item_id"] == art["item_id"]
    assert f["artifact"]["id"] == art["id"] and f["item"]["id"] == art["item_id"]
    title = one(env, "SELECT title FROM artifacts WHERE id=?", art["id"])
    assert f["title"] == " ".join(title.split())
    p = f["provenance"]
    assert set(p) == ITEM_PROV_KEYS | {"locator", "artifact"}
    assert p["artifact"] == {"type": "chat.message", "locator": art["locator"],
                             "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(art["ts"]))}
    assert p["locator"] == art["locator"] and p["item_id"] == art["item_id"]
    fam = links_of(f, "family")
    assert fam[0]["item_id"] == art["item_id"] and fam[0]["label"].startswith("Source item of this record")
    chat = json.loads(art["data"])["chat"]
    order = chat_order(env, art["item_id"], chat)
    k = order.index(art["id"])
    assert [x["artifact_id"] for x in links_of(f, "conversation")] == order[max(0, k - 10):k] + order[k + 1:k + 11]
    assert [x["entity_id"] for x in links_of(f, "identifier")] == [entity_id(env, IBAN_DE28)]
    assert any(x["label"].startswith("Sender: ") for x in links_of(f, "participant"))
    api(env, "POST", "/findings", 404, json={"target": {"kind": "artifact", "artifact_id": 99999999}})


def test_entity_findings(env):
    de28 = entity_id(env, IBAN_DE28)
    f = create(env, {"kind": "entity", "entity_id": de28})
    assert f["target_kind"] == "entity" and f["item_id"] is None and f["entity"]["id"] == de28
    assert f["title"] == "DE28 9998 8877 0123 4567 89"
    p = f["provenance"]
    n = one(env, "SELECT COUNT(*) FROM entity_hits WHERE entity_id=?", de28)
    assert set(p) == {"item_id", "entity", "captured_at", "tool_version"} and p["item_id"] is None
    assert p["entity"]["value"] == IBAN_DE28 and p["entity"]["items"] == n and len(p["entity"]["custodians"]) >= 2
    con = links_of(f, "connected")
    assert len(con) == min(50, n) and all(x["label"].startswith("Contains IBAN DE28") for x in con)

    phone = entity_id(env, "+447700900311")
    f = create(env, {"kind": "entity", "entity_id": phone})
    ravi = entity_id(env, "ravi.mehta@meridianspares.test")
    part = {x["entity_id"]: x["label"] for x in links_of(f, "participant")}
    assert ravi in part and "identity resolution" in part[ravi] and "contact card" in part[ravi]
    api(env, "POST", "/findings", 404, json={"target": {"kind": "entity", "entity_id": 99999999}})


def test_create_validation(env):
    iid = email_id(env, "Invoice BRC-2024-011")
    cases = [({}, 400), ({"target": {"kind": "file", "item_id": iid}}, 400), ({"target": "x"}, 400),
             ({"target": {"kind": "item"}}, 400), ({"target": {"kind": "item", "item_id": True}}, 400),
             ({"target": {"kind": "item", "item_id": 99999999}}, 404),
             ({"target": {"kind": "item", "item_id": iid}, "significance": "urgent"}, 400),
             ({"target": {"kind": "item", "item_id": iid}, "folder_id": 99999999}, 404),
             ({"target": {"kind": "item", "item_id": iid}, "title": "x" * 501}, 400),
             ({"target": {"kind": "item", "item_id": iid}, "comment": 5}, 400)]
    n0 = one(env, "SELECT COUNT(*) FROM findings")
    for body, code in cases:
        r = api(env, "POST", "/findings", code, json=body)
        assert r["detail"], body
    assert one(env, "SELECT COUNT(*) FROM findings") == n0
    f = create(env, {"kind": "item", "item_id": iid}, title="  Custom title  ")
    assert f["title"] == "Custom title" and f["significance"] == "supporting"


# ================================================================== read / update / delete
def test_list_get_update_delete(env):
    fo = api(env, "POST", "/findings/folders", json={"name": "T3 Review"})
    iid = email_id(env, "Invoice BRC-2024-011")
    a = create(env, {"kind": "item", "item_id": iid}, folder_id=fo["id"], title="T3 alpha", comment="needle-xyz")
    b = create(env, {"kind": "entity", "entity_id": entity_id(env, IBAN_DE28)}, folder_id=fo["id"],
               significance="review")
    lst = api(env, "GET", "/findings", params={"folder_id": fo["id"]})
    assert lst["total"] == 2 and [x["id"] for x in lst["items"]] == [a["id"], b["id"]]
    assert all("links" not in x and x["link_count"] == len(api(env, "GET", f"/findings/{x['id']}")["links"])
               for x in lst["items"])
    assert lst["items"][0]["item"]["id"] == iid and lst["items"][1]["entity"]["value"] == IBAN_DE28
    assert [x["id"] for x in api(env, "GET", "/findings", params={"folder_id": fo["id"], "significance": "review"})[
        "items"]] == [b["id"]]
    assert [x["id"] for x in api(env, "GET", "/findings", params={"q": "needle-xyz"})["items"]] == [a["id"]]
    api(env, "GET", "/findings", 400, params={"significance": "bogus"})
    api(env, "GET", "/findings", 400, params={"folder_id": "abc"})
    api(env, "GET", "/findings", 404, params={"folder_id": 99999999})
    api(env, "GET", "/findings/99999999", 404)

    u = api(env, "PUT", f"/findings/{a['id']}", json={"title": "T3 alpha (rev)", "comment": None,
                                                       "significance": "key"})
    assert (u["title"], u["comment"], u["significance"], u["updated_by"]) == ("T3 alpha (rev)", None, "key",
                                                                              "Examiner QA")
    rec = audit_rows(env, f"finding:{a['id']}", "finding.update")[-1]["detail"]
    assert rec["before"] == {"title": "T3 alpha", "comment": "needle-xyz", "significance": "supporting"}
    assert rec["after"] == {"title": "T3 alpha (rev)", "comment": None, "significance": "key"}
    n_audit = len(audit_rows(env, f"finding:{a['id']}"))
    api(env, "PUT", f"/findings/{a['id']}", json={"title": "T3 alpha (rev)"})       # no change -> no audit
    assert len(audit_rows(env, f"finding:{a['id']}")) == n_audit
    api(env, "PUT", f"/findings/{a['id']}", 400, json={"title": ""})
    api(env, "PUT", f"/findings/{a['id']}", 400, json={"significance": "x"})
    api(env, "PUT", f"/findings/{a['id']}", 404, json={"folder_id": 99999999})
    u = api(env, "PUT", f"/findings/{a['id']}", json={"position": 5})                # clamp to the end
    assert u["position"] == 1 and api(env, "GET", f"/findings/{b['id']}")["position"] == 0
    u = api(env, "PUT", f"/findings/{a['id']}", json={"folder_id": None})            # to Unfiled, appended
    assert u["folder_id"] is None
    assert api(env, "GET", "/findings", params={"folder_id": "unfiled"})["items"][-1]["id"] == a["id"]
    rec = audit_rows(env, f"finding:{a['id']}", "finding.update")[-1]["detail"]
    assert rec["before"]["folder_id"] == fo["id"] and rec["after"]["folder_id"] is None

    full = api(env, "GET", f"/findings/{a['id']}")
    r = api(env, "DELETE", f"/findings/{a['id']}")
    assert r == {"ok": True, "id": a["id"]}
    api(env, "GET", f"/findings/{a['id']}", 404)
    assert one(env, "SELECT COUNT(*) FROM finding_links WHERE finding_id=?", a["id"]) == 0
    rec = audit_rows(env, f"finding:{a['id']}", "finding.delete")[-1]["detail"]
    snap = rec["finding"]
    assert snap["title"] == "T3 alpha (rev)" and snap["item_id"] == iid and snap["provenance"] == full["provenance"]
    assert len(snap["links"]) == len(full["links"])
    api(env, "DELETE", f"/findings/{a['id']}", 404)


def test_ids_are_never_reused(env):
    iid = email_id(env, "Invoice BRC-2024-011")
    fo = api(env, "POST", "/findings/folders", json={"name": "T7 temp"})
    f = create(env, {"kind": "item", "item_id": iid}, folder_id=fo["id"])
    lk = api(env, "POST", f"/findings/{f['id']}/links", json={"entity_id": entity_id(env, IBAN_DE28)})
    api(env, "DELETE", f"/findings/{f['id']}")
    api(env, "DELETE", f"/findings/folders/{fo['id']}")
    fo2 = api(env, "POST", "/findings/folders", json={"name": "T7 temp"})
    g = create(env, {"kind": "item", "item_id": iid}, folder_id=fo2["id"])
    assert fo2["id"] > fo["id"] and g["id"] > f["id"]
    assert min(x["id"] for x in g["links"]) > max([x["id"] for x in f["links"]] + [lk["id"]])


def test_reorder(env):
    fa = api(env, "POST", "/findings/folders", json={"name": "T4 A"})
    fb = api(env, "POST", "/findings/folders", json={"name": "T4 B"})
    iid = email_id(env, "Invoice BRC-2024-011")
    a, b, c = (create(env, {"kind": "item", "item_id": iid}, folder_id=fa["id"], title=t)["id"] for t in "abc")
    x = create(env, {"kind": "item", "item_id": iid}, folder_id=fb["id"], title="x")["id"]
    r = api(env, "POST", "/findings/reorder", json={"folder_id": fa["id"], "ids": [c, a]})
    assert r["order"] == [c, a, b]
    got = api(env, "GET", "/findings", params={"folder_id": fa["id"]})["items"]
    assert [(f["id"], f["position"]) for f in got] == [(c, 0), (a, 1), (b, 2)]
    r = api(env, "POST", "/findings/reorder", json={"folder_id": fa["id"], "ids": [c, x, a, b]})   # move x in
    assert r["order"] == [c, x, a, b] and api(env, "GET", f"/findings/{x}")["folder_id"] == fa["id"]
    assert api(env, "GET", "/findings", params={"folder_id": fb["id"]})["total"] == 0
    rec = audit_rows(env, f"finding_folder:{fa['id']}", "finding.reorder")[-1]["detail"]
    assert rec["order_before"] == [c, a, b] and rec["order_after"] == [c, x, a, b]
    assert rec["moved"] == [{"id": x, "from_folder_id": fb["id"]}]
    api(env, "POST", "/findings/reorder", 400, json={"folder_id": fa["id"], "ids": [a, a]})
    api(env, "POST", "/findings/reorder", 400, json={"ids": [a]})
    api(env, "POST", "/findings/reorder", 400, json={"folder_id": fa["id"], "ids": []})
    api(env, "POST", "/findings/reorder", 404, json={"folder_id": fa["id"], "ids": [99999999]})
    api(env, "POST", "/findings/reorder", 404, json={"folder_id": 99999999, "ids": [a]})


# ================================================================== links
def test_examiner_links_include_exclude_delete(env):
    iid = email_id(env, "Invoice BRC-2024-011")
    f = create(env, {"kind": "item", "item_id": iid})
    other = one(env, "SELECT id FROM items WHERE is_dir=0 AND name LIKE '%.jpg' ORDER BY id LIMIT 1")
    lk = api(env, "POST", f"/findings/{f['id']}/links", json={"item_id": other, "label": "Photo of the container"})
    assert (lk["kind"], lk["source"], lk["included"], lk["item_id"], lk["label"]) == \
        ("related", "examiner", True, other, "Photo of the container")
    assert lk["item"]["id"] == other
    ea = api(env, "POST", f"/findings/{f['id']}/links", json={"entity_id": entity_id(env, IBAN_DE28)})
    assert ea["label"] == "IBAN DE28 9998 8877 0123 4567 89"
    art = chat_artifact(env, "Pay balance")["id"]
    aa = api(env, "POST", f"/findings/{f['id']}/links", json={"artifact_id": art})
    assert aa["artifact"]["id"] == art
    api(env, "POST", f"/findings/{f['id']}/links", 409, json={"item_id": other})
    api(env, "POST", f"/findings/{f['id']}/links", 400, json={"item_id": other, "entity_id": 1})
    api(env, "POST", f"/findings/{f['id']}/links", 400, json={})
    api(env, "POST", f"/findings/{f['id']}/links", 400, json={"item_id": other, "kind": "family"})
    api(env, "POST", f"/findings/{f['id']}/links", 404, json={"item_id": 99999999})
    api(env, "POST", "/findings/99999999/links", 404, json={"item_id": other})
    g = api(env, "GET", f"/findings/{f['id']}")
    assert [x["source"] for x in g["links"]][-3:] == ["examiner"] * 3          # examiner links last

    auto = links_of(g, "identifier")[0]
    r = api(env, "PUT", f"/findings/{f['id']}/links/{auto['id']}", json={"included": False})
    assert r["included"] is False
    rec = audit_rows(env, f"finding:{f['id']}", "finding.link.update")[-1]["detail"]
    assert rec["link_id"] == auto["id"] and rec["before"] == {"included": True} and rec["after"] == {"included": False}
    assert rec["entity_id"] == auto["entity_id"] and rec["kind"] == "identifier"
    api(env, "PUT", f"/findings/{f['id']}/links/{auto['id']}", 400, json={"included": "no"})
    api(env, "PUT", f"/findings/{f['id']}/links/99999999", 404, json={"included": True})
    r = api(env, "DELETE", f"/findings/{f['id']}/links/{auto['id']}", 409)
    assert "included" in r["detail"]
    api(env, "DELETE", f"/findings/{f['id']}/links/{lk['id']}")
    assert lk["id"] not in {x["id"] for x in api(env, "GET", f"/findings/{f['id']}")["links"]}
    rec = audit_rows(env, f"finding:{f['id']}", "finding.link.delete")[-1]["detail"]
    assert rec["link_id"] == lk["id"] and rec["item_id"] == other and rec["source"] == "examiner"
    assert audit_rows(env, f"finding:{f['id']}", "finding.link.add")[0]["detail"]["label"] == "Photo of the container"


def test_refresh_links_keeps_examiner_links_and_exclusions(env):
    iid = email_id(env, "Invoice BRC-2024-011")
    f = create(env, {"kind": "item", "item_id": iid})
    fid = f["id"]
    ex_item = one(env, "SELECT id FROM items WHERE is_dir=0 AND name LIKE '%.jpg' ORDER BY id LIMIT 1")
    lk = api(env, "POST", f"/findings/{fid}/links", json={"item_id": ex_item})
    excl = links_of(f, "identifier")[0]
    api(env, "PUT", f"/findings/{fid}/links/{excl['id']}", json={"included": False})
    victim = links_of(f, "thread")[0]
    # simulate stale data: one auto link vanished, one obsolete auto link exists
    path = os.path.join(env["ws"], env["c"] + ".case", "case.db")
    w = sqlite3.connect(path, timeout=30)
    w.execute("DELETE FROM finding_links WHERE id=?", (victim["id"],))
    bogus = w.execute("INSERT INTO finding_links(finding_id, kind, item_id, label, source, included, created_at) "
                      "VALUES (?, 'connected', ?, 'obsolete', 'auto', 1, 0)", (fid, ex_item)).lastrowid
    w.commit()
    w.close()
    g = api(env, "POST", f"/findings/{fid}/refresh-links")
    key = [(x["kind"], x["item_id"], x["artifact_id"], x["entity_id"], x["label"]) for x in f["links"]]
    gkey = [(x["kind"], x["item_id"], x["artifact_id"], x["entity_id"], x["label"]) for x in g["links"]
            if x["source"] == "auto"]
    assert gkey == key, "refresh recomputes exactly the same auto links in the same order"
    assert "obsolete" not in {x["label"] for x in g["links"]}
    old_ids = {x["id"] for x in f["links"]} | {bogus}
    assert not old_ids & {x["id"] for x in g["links"] if x["source"] == "auto"}, "link ids are not reused"
    ex = [x for x in g["links"] if x["source"] == "examiner"]
    assert [(x["id"], x["item_id"]) for x in ex] == [(lk["id"], ex_item)]
    still = [x for x in g["links"] if x["kind"] == "identifier" and x["entity_id"] == excl["entity_id"]]
    assert still and still[0]["included"] is False
    assert sum(1 for x in g["links"] if not x["included"]) == 1
    rec = audit_rows(env, f"finding:{fid}", "finding.links.refresh")[-1]["detail"]
    assert [(a["kind"], a["item_id"]) for a in rec["added"]] == [("thread", victim["item_id"])]
    assert [(a["kind"], a["item_id"], a["label"]) for a in rec["removed"]] == [("connected", ex_item, "obsolete")]
    assert [a["entity_id"] for a in rec["excluded_preserved"]] == [excl["entity_id"]]
    assert rec["kept"] == len(key) - 1
    new_by_key = {(x["kind"], x["item_id"], x["artifact_id"], x["entity_id"]): x["id"] for x in g["links"]}
    old_by_id = {x["id"]: (x["kind"], x["item_id"], x["artifact_id"], x["entity_id"]) for x in f["links"]}
    assert len(rec["link_ids"]) == rec["kept"]
    assert all(new_by_key[old_by_id[o]] == n for o, n in rec["link_ids"])
    api(env, "POST", "/findings/99999999/refresh-links", 404)


def test_item_findings_endpoint(env):
    iid = email_id(env, "Invoice BRC-2024-011")
    f = create(env, {"kind": "item", "item_id": iid})
    att = one(env, "SELECT id FROM items WHERE parent_id=? ORDER BY id LIMIT 1", iid)
    r = api(env, "GET", f"/items/{iid}/findings")
    mine = [x for x in r["items"] if x["id"] == f["id"]]
    assert mine and mine[0]["match"] == "target" and r["total"] == len(r["items"])
    r = api(env, "GET", f"/items/{att}/findings")
    mine = [x for x in r["items"] if x["id"] == f["id"]]
    assert mine and mine[0]["match"] == "link" and mine[0]["link_kinds"] == ["family"]
    art = chat_artifact(env, "Pay balance")
    fa = create(env, {"kind": "artifact", "artifact_id": art["id"]})
    assert fa["id"] in {x["id"] for x in api(env, "GET", f"/items/{art['item_id']}/findings")["items"]}
    api(env, "GET", "/items/99999999/findings", 404)


# ================================================================== report builder API
def test_load_report_findings(env):
    from analyser.features.findings import load_report_findings
    top = api(env, "POST", "/findings/folders", json={"name": "T5 Report"})
    sub = api(env, "POST", "/findings/folders", json={"name": "T5 Sub", "parent_id": top["id"]})
    iid = email_id(env, "Invoice BRC-2024-011")
    f1 = create(env, {"kind": "item", "item_id": iid}, folder_id=sub["id"])
    f2 = create(env, {"kind": "entity", "entity_id": entity_id(env, IBAN_DE28)}, folder_id=top["id"])
    create(env, {"kind": "item", "item_id": iid})                                   # unfiled
    off = links_of(f1, "connected")[0]
    api(env, "PUT", f"/findings/{f1['id']}/links/{off['id']}", json={"included": False})

    path = os.path.join(env["ws"], env["c"] + ".case", "case.db")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)                         # plain connection
    try:
        out = load_report_findings(con)
        assert con.row_factory is None
        folders = [g["folder"] for g in out]
        api_tree = api(env, "GET", "/findings/folders")
        assert [f["id"] for f in folders] == [f["id"] for f in api_tree] + [None]
        assert folders[-1]["name"] == "Unfiled" and folders[-1]["count"] == len(out[-1]["findings"])
        by = {g["folder"]["id"]: g for g in out}
        assert by[sub["id"]]["folder"]["depth"] == 1 and by[sub["id"]]["folder"]["path"] == "T5 Report / T5 Sub"
        rf1 = by[sub["id"]]["findings"][0]
        assert rf1["id"] == f1["id"] and rf1["item"]["id"] == iid and rf1["provenance"] == f1["provenance"]
        assert all(x["included"] for x in rf1["links"]) and off["id"] not in {x["id"] for x in rf1["links"]}
        assert len(rf1["links"]) == len(f1["links"]) - 1
        assert all(x.get("item") or x.get("entity") or x.get("artifact") or x["kind"] == "participant"
                   for x in rf1["links"])
        assert by[top["id"]]["findings"][0]["id"] == f2["id"] and by[top["id"]]["findings"][0]["entity"]
        sel = load_report_findings(con, [sub["id"], None])
        assert [g["folder"]["id"] for g in sel] == [sub["id"], None]
        with pytest.raises(ValueError):
            load_report_findings(con, [99999999])
        assert load_report_findings(con) == out                                     # deterministic
    finally:
        con.close()


# ================================================================== concurrency / performance / determinism
def test_writes_wait_for_a_concurrent_writer(env):
    iid = email_id(env, "Invoice BRC-2024-011")
    path = os.path.join(env["ws"], env["c"] + ".case", "case.db")
    w = sqlite3.connect(path, timeout=30, isolation_level=None, check_same_thread=False)
    w.execute("BEGIN IMMEDIATE")                        # e.g. the ingest process holding the write lock
    threading.Timer(0.6, lambda: w.execute("COMMIT")).start()
    t0 = time.perf_counter()
    f = create(env, {"kind": "item", "item_id": iid})
    assert time.perf_counter() - t0 >= 0.4 and f["id"]
    w.close()

    fo = api(env, "POST", "/findings/folders", json={"name": "T6 Concurrent"})
    errors, ids = [], []

    def worker():
        try:
            ids.append(create(env, {"kind": "item", "item_id": iid}, folder_id=fo["id"])["id"])
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    ts = [threading.Thread(target=worker) for _ in range(6)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors
    got = api(env, "GET", "/findings", params={"folder_id": fo["id"]})["items"]
    assert sorted(x["id"] for x in got) == sorted(ids) and [x["position"] for x in got] == list(range(6))


def test_create_performance_on_demo_case(env):
    iid = email_id(env, "Invoice BRC-2024-011")
    art = chat_artifact(env, "Pay balance")
    targets = [{"kind": "item", "item_id": iid}, {"kind": "artifact", "artifact_id": art["id"]},
               {"kind": "entity", "entity_id": entity_id(env, IBAN_DE28)},
               {"kind": "item", "item_id": art["item_id"]}]
    for t in targets:
        create(env, t)                                    # warm-up (identity resolution cache)
        best = min(_timed(env, t) for _ in range(3))
        assert best < 0.3, (t, best)


def _timed(env, target) -> float:
    t0 = time.perf_counter()
    create(env, target)
    return time.perf_counter() - t0


def test_auto_links_deterministic(env):
    from analyser.core.case import Case
    from analyser.features.linking import compute_auto_links
    case = Case(os.path.join(env["ws"], env["c"] + ".case"), readonly=True)
    try:
        iid = email_id(env, "Invoice BRC-2024-011")
        row = {"target_kind": "item", "item_id": iid, "artifact_id": None, "entity_id": None, "excerpt": None}
        a = compute_auto_links(case.db, row)
        b = compute_auto_links(case.db, dict(row))
        assert a == b and a
        assert all(set(x) == {"kind", "item_id", "artifact_id", "entity_id", "label"} for x in a)
    finally:
        case.close()
