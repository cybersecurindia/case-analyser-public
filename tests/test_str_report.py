"""§6 Search term report: hand-computed expectations on a synthetic case, keyword list == ad-hoc, scope,
CSV/HTML exports with audit, and the demo case."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import TOOL_VERSION, Case
from analyser.features import str_report

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(*args):
    r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True,
                       timeout=900)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-4000:]
    return r.stdout


def demo_case(tmp_path_factory) -> tuple[str, str]:
    """Operation Silver Harbour demo data ingested with custodians (shared by the feature test modules)."""
    base = tmp_path_factory.getbasetemp()
    data, ws, marker = base / "shared_demo_data", base / "shared_demo_ws", base / "shared_demo_ws.ready"
    if marker.exists():
        return str(ws), marker.read_text().strip()
    if not (data / "README_DEMO.txt").exists():
        _run("demo-data", "--out", str(data))
    shutil.rmtree(ws, ignore_errors=True)
    cid = _run("create-case", "--workspace", str(ws), "--name", "Silver Harbour", "--examiner", "DC Test").strip()
    for folder, cust in (("Phone_Extraction_Sam_Okoro", "Sam Okoro"), ("Custodian_A_Ravi_Mehta", "Ravi Mehta"),
                         ("Custodian_B_Laura_Finch", "Laura Finch"), ("Seized_USB_Drive", None)):
        args = ["ingest", "--workspace", str(ws), "--case", cid, "--path", str(data / folder), "--no-ocr",
                "--password", "Harbour2024!"]
        if cust:
            args += ["--custodian", cust]
        _run(*args)
    marker.write_text(cid)
    return str(ws), cid


# ------------------------------------------------------------------ synthetic case
# id, parent, family, custodian, name, category, is_dir, is_container, is_duplicate, text
ITEMS = [
    (1, None, None, "Alice", "docs", None, 1, 1, 0, None),
    (2, 1, 2, "Alice", "note1.txt", "Text", 0, 0, 0, "the cocaine shipment arrives tuesday. cocaine again."),
    (3, 1, 3, "Alice", "note2.txt", "Text", 0, 0, 0, "cash only please"),
    (4, 1, 4, "Alice", "mail1.eml", "Email", 0, 1, 0, "From: x@y.test\nSubject: hello\n\ncash deposit tomorrow"),
    (5, 4, 4, "Alice", "att1.txt", "Text", 0, 0, 0, "cocaine invoice 4400"),
    (6, 4, 4, "Alice", "att2.pdf", "PDF", 0, 0, 0, "terms and conditions"),
    (7, None, 7, "Bob", "mail2.eml", "Email", 0, 1, 0, "From: z@y.test\nSubject: re\n\nlaundering proceeds via the usual route"),
    (8, 7, 7, "Bob", "att3.txt", "Text", 0, 0, 0, "nothing relevant"),
    (9, 7, 7, "Bob", "nested.zip", "Archive", 0, 1, 0, ""),
    (10, 9, 7, "Bob", "deep.txt", "Text", 0, 0, 0, "Cocaine COCAINE cocaine"),
    (11, None, 11, "Bob", "bob_cash.txt", "Text", 0, 0, 0, "ledger 2024 5000"),          # 'cash' in the NAME
    (12, None, 12, "Bob", "dup_note1.txt", "Text", 0, 0, 1, "the cocaine shipment arrives tuesday. cocaine again."),
]
TERMS = ["cocaine", "cash", "launder*", "shipment", r"/\b\d{4}\b/", "case:COCAINE", "heroin"]
# hand-computed: (items, hits, unique, with_family, by_custodian, by_category)
EXPECTED = {
    "cocaine": ({2, 5, 10, 12}, 8, 0, 9, [("Alice", 2), ("Bob", 2)], [("Text", 4)]),
    "cash": ({3, 4, 11}, 3, 2, 5, [("Alice", 2), ("Bob", 1)], [("Text", 2), ("Email", 1)]),
    "launder*": ({7}, 1, 1, 4, [("Bob", 1)], [("Email", 1)]),
    "shipment": ({2, 12}, 2, 0, 2, [("Alice", 1), ("Bob", 1)], [("Text", 2)]),
    r"/\b\d{4}\b/": ({5, 11}, 3, 0, 4, [("Alice", 1), ("Bob", 1)], [("Text", 2)]),
    "case:COCAINE": ({10}, 1, 0, 4, [("Bob", 1)], [("Text", 1)]),
    "heroin": (set(), 0, 0, 0, [], []),
}


@pytest.fixture()
def synth(tmp_path):
    ws = tmp_path / "ws"
    case = Case.create(str(ws), "STR Test", examiner="DC Examiner")
    case.set_info("case_number", "OP-2026-042")
    case.set_info("agency", "Example Constabulary")
    db = case.db
    cust = {n: case.custodian_id(n) for n in ("Alice", "Bob")}
    now = time.time()
    for ev, n in ((1, "Alice"), (2, "Bob")):
        db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status) VALUES (?,?,?,?,?,'done')",
                   (ev, f"ev{ev}", "/src", cust[n], now))
    for iid, parent, fam, c, name, cat, is_dir, cont, dup, text in ITEMS:
        db.execute("INSERT INTO items(id, evidence_id, parent_id, family_id, custodian_id, vpath, name, ext, is_dir, "
                   "is_container, category, is_duplicate, dup_of, text_len) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (iid, 1 if c == "Alice" else 2, parent, fam, cust[c], f"ev:/{iid}/{name}", name,
                    name.rsplit(".", 1)[-1] if "." in name else "", is_dir, cont, cat, dup, 2 if dup else None,
                    len(text or "")))
        if not is_dir:
            db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)", (iid, name, text, ""))
    db.commit()
    case.close()
    return str(ws), case.id


def _rows(rep):
    return {t["display"]: t for t in rep["terms"]}


def _check(rep, expected=EXPECTED):
    rows = _rows(rep)
    assert list(rows) == list(expected)
    for term, (items, hits, uniq, fam, by_c, by_k) in expected.items():
        t = rows[term]
        assert (t["items"], t["hits"], t["unique_items"], t["items_with_family"]) == (len(items), hits, uniq, fam), term
        assert [(x["name"], x["items"]) for x in t["by_custodian"]] == by_c, term
        assert [(x["category"], x["items"]) for x in t["by_category"]] == by_k, term


def test_compute_adhoc_hand_computed(synth):
    ws, cid = synth
    case = Case(os.path.join(ws, cid + ".case"), readonly=True)
    try:
        rep = str_report.compute(case.db, terms=TERMS)
    finally:
        case.close()
    _check(rep)
    assert rep["totals"]["items_any"] == 8 and rep["totals"]["hits"] == 18 and rep["totals"]["with_family"] == 11
    assert [(x["name"], x["items"]) for x in rep["totals"]["by_custodian"]] == [("Alice", 4), ("Bob", 4)]
    assert [(x["category"], x["items"]) for x in rep["totals"]["by_category"]] == [("Text", 6), ("Email", 2)]
    assert rep["items_in_scope"] == 11 and rep["scope"] is None and rep["source"] == {"type": "ad_hoc"}
    rx = _rows(rep)[r"/\b\d{4}\b/"]
    assert rx["is_regex"] and rx["term"] == r"\b\d{4}\b" and not rx["case_sensitive"] and rx["keyword_id"] is None
    cs = _rows(rep)["case:COCAINE"]
    assert cs["case_sensitive"] and cs["term"] == "COCAINE"
    assert rep["case"] == {"name": "STR Test", "case_number": "OP-2026-042", "agency": "Example Constabulary",
                           "unit": None, "examiner": "DC Examiner"}
    assert rep["tool"] == {"name": "Case Analyser", "version": TOOL_VERSION}
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", rep["generated_at"])
    assert {d["column"] for d in rep["definitions"]} >= {"Items", "Hits", "Unique items", "Items incl. family"}


def test_scope(synth):
    ws, cid = synth
    case = Case(os.path.join(ws, cid + ".case"), readonly=True)
    try:
        bob = str_report.compute(case.db, terms=TERMS, scope={"filters": {"custodian": ["Bob"]}})
        email = str_report.compute(case.db, terms=TERMS, scope={"filters": {"category": ["Email"]}})
        with pytest.raises(ValueError):
            str_report.compute(case.db, terms=TERMS, scope="custodian:Bob")
        with pytest.raises(ValueError):
            str_report.compute(case.db, list_id=1, terms=["x"])
        with pytest.raises(ValueError):
            str_report.compute(case.db)
        with pytest.raises(LookupError):
            str_report.compute(case.db, list_id=99)
        with pytest.raises(ValueError):
            str_report.compute(case.db, terms=["/[unclosed/"])
    finally:
        case.close()
    assert bob["items_in_scope"] == 6 and "custodian" in bob["scope_description"]
    r = _rows(bob)
    assert (r["cocaine"]["items"], r["cocaine"]["hits"], r["cocaine"]["items_with_family"]) == (2, 5, 5)
    assert (r["cash"]["items"], r["cash"]["unique_items"]) == (1, 0)           # item 11 also hit by the regex
    assert bob["totals"]["items_any"] == 4
    # family expansion is NOT limited by the scope: the e-mails' attachments are counted
    r = _rows(email)
    assert email["items_in_scope"] == 2
    assert (r["cash"]["items"], r["cash"]["unique_items"], r["cash"]["items_with_family"]) == (1, 1, 3)
    assert (r["launder*"]["items"], r["launder*"]["unique_items"], r["launder*"]["items_with_family"]) == (1, 1, 4)
    assert r["cocaine"]["items"] == 0 and email["totals"]["with_family"] == 7


def _wait_job(cl, cid, job_id):
    for _ in range(600):
        j = cl.get(f"/api/cases/{cid}/jobs/{job_id}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_keyword_list_and_exports(synth):
    ws, cid = synth
    with TestClient(create_app(ws)) as cl:
        kl = cl.post(f"/api/cases/{cid}/keyword-lists", json={"name": "Drugs & money", "terms": "\n".join(TERMS)}).json()
        assert _wait_job(cl, cid, kl["job_id"])["status"] == "done"
        r = cl.post(f"/api/cases/{cid}/reports/search-terms", json={"list_id": kl["id"]})
        assert r.status_code == 200, r.text
        rep = r.json()
        _check(rep)                                                  # stored list hits == hand computation
        assert rep["source"]["type"] == "keyword_list" and rep["source"]["list_name"] == "Drugs & money"
        assert rep["source"]["list_last_run"] and all(isinstance(t["keyword_id"], int) for t in rep["terms"])
        adhoc = cl.post(f"/api/cases/{cid}/reports/search-terms", json={"terms": TERMS}).json()
        strip = lambda x: [{k: v for k, v in t.items() if k != "keyword_id"} for t in x["terms"]]  # noqa: E731
        assert strip(adhoc) == strip(rep) and adhoc["totals"] == rep["totals"]
        scoped = cl.post(f"/api/cases/{cid}/reports/search-terms",
                         json={"list_id": kl["id"], "scope": {"filters": {"custodian": ["Bob"]}}}).json()
        assert scoped["totals"]["items_any"] == 4 and scoped["items_in_scope"] == 6
        # errors
        assert cl.post(f"/api/cases/{cid}/reports/search-terms", json={}).status_code == 400
        assert cl.post(f"/api/cases/{cid}/reports/search-terms", json={"list_id": kl["id"], "terms": ["x"]}).status_code == 400
        assert cl.post(f"/api/cases/{cid}/reports/search-terms", json={"list_id": 999}).status_code == 404
        assert cl.post(f"/api/cases/{cid}/reports/search-terms", json={"terms": ["/(/"]}).status_code == 400
        assert cl.post(f"/api/cases/{cid}/reports/search-terms", json={"terms": ["x"], "scope": "q"}).status_code == 400
        # CSV
        hdr = {"X-Examiner": "DC Reporter"}
        c = cl.get(f"/api/cases/{cid}/reports/search-terms.csv", params={"list_id": kl["id"]}, headers=hdr)
        assert c.status_code == 200 and c.headers["content-type"].startswith("text/csv")
        assert c.headers["content-disposition"].startswith("attachment;")
        assert hashlib.sha256(c.content).hexdigest() == c.headers["x-content-sha256"]
        rows = list(csv.reader(io.StringIO(c.content.decode("utf-8-sig"))))
        kv = {r[0]: r[1] for r in rows if len(r) == 2}
        assert rows[0] == ["Search term report"]
        assert kv["Case"] == "STR Test" and kv["Case number / reference"] == "OP-2026-042"
        assert kv["Case examiner"] == "DC Examiner" and kv["Report generated by"] == "DC Reporter"
        assert kv["Tool"] == f"Case Analyser {TOOL_VERSION}" and kv["Items in scope"] == "11"
        assert "Drugs & money" in kv["Terms source"]
        head = rows.index(str_report.TABLE_COLUMNS)
        table = rows[head + 1: head + 1 + len(TERMS) + 1]
        assert [r[1] for r in table[:-1]] == TERMS
        assert table[0][2:8] == ["Literal", "no", "4", "8", "0", "9"] and table[0][8] == "Alice: 2; Bob: 2"
        assert table[4][2] == "Regular expression" and table[5][3] == "yes"
        assert table[-1][1] == "Total (any term)" and table[-1][4:8] == ["8", "18", "", "11"]
        assert ["Definitions"] in rows
        # GET with ad-hoc terms + scope as query parameters
        g = cl.get(f"/api/cases/{cid}/reports/search-terms.csv",
                   params={"terms": ["cocaine", "cash"], "scope": json.dumps({"filters": {"custodian": ["Alice"]}})})
        assert g.status_code == 200 and "Ad-hoc terms" in g.content.decode("utf-8-sig")
        # HTML (POST body)
        h = cl.post(f"/api/cases/{cid}/reports/search-terms.html", json={"list_id": kl["id"]}, headers=hdr)
        assert h.status_code == 200 and h.headers["content-type"].startswith("text/html")
        assert h.headers["content-disposition"].startswith("inline;")
        doc = h.text
        for needle in ("STR Test", "OP-2026-042", "Example Constabulary", "DC Examiner", "DC Reporter",
                       f"Case Analyser {TOOL_VERSION}", rep["generated_at"][:10], "Generated (UTC)",
                       "Drugs &amp; money", r"<code>/\b\d{4}\b/</code>", "<code>case:COCAINE</code>",
                       "<code>launder*</code>", "Definitions", "Items incl. family", "Total (any term)"):
            assert needle in doc, needle
        assert "<script" not in doc.lower() and not re.search(r"(src|href)\s*=", doc, re.I)
        assert doc.index("Results") < doc.index("Definitions")
        assert cl.get(f"/api/cases/{cid}/reports/search-terms.html",
                      params={"list_id": kl["id"], "download": 1}).headers["content-disposition"].startswith("attachment;")
        cl.app.state.ca.audit_flush()
    case = Case(os.path.join(ws, cid + ".case"), readonly=True)
    try:
        aud = [(a, t, json.loads(d)) for a, t, d in case.db.execute(
            "SELECT actor, target, detail FROM audit WHERE action='report.search_terms' ORDER BY id")]
    finally:
        case.close()
    assert len(aud) == 4                      # csv, csv (GET ad-hoc), html, html download; JSON previews not audited
    assert aud[0][0] == "DC Reporter" and aud[0][1] == f"list:{kl['id']}" and aud[0][2]["format"] == "csv"
    assert aud[0][2]["sha256"] == c.headers["x-content-sha256"] and aud[0][2]["items_any"] == 8
    assert aud[1][1] == "ad-hoc" and aud[2][2]["sha256"] == h.headers["x-content-sha256"]


def test_render_functions_are_self_contained(synth):
    ws, cid = synth
    case = Case(os.path.join(ws, cid + ".case"), readonly=True)
    try:
        rep = str_report.compute(case.db, terms=["<b>cash</b>", "cash"])
    finally:
        case.close()
    frag = str_report.html_fragment(rep, heading_level=3)
    assert "<h3>Results</h3>" in frag and "<html" not in frag
    assert "&lt;b&gt;cash&lt;/b&gt;" in frag and "<b>cash</b>" not in frag      # escaped
    assert str_report.render_csv(rep).startswith("\ufeffSearch term report")


# ------------------------------------------------------------------ demo case
@pytest.mark.slow
def test_demo_str(tmp_path_factory):
    ws, cid = demo_case(tmp_path_factory)
    terms = open(os.path.join(ROOT, "demo", "keywords_operation_silver_harbour.txt"), encoding="utf-8").read()
    with TestClient(create_app(ws)) as cl:
        lists = {x["name"]: x for x in cl.get(f"/api/cases/{cid}/keyword-lists").json()}
        if "Silver Harbour (STR test)" in lists:
            lid = lists["Silver Harbour (STR test)"]["id"]
        else:
            kl = cl.post(f"/api/cases/{cid}/keyword-lists", json={"name": "Silver Harbour (STR test)",
                                                                   "terms": terms}).json()
            assert _wait_job(cl, cid, kl["job_id"])["status"] == "done"
            lid = kl["id"]
        rep = cl.post(f"/api/cases/{cid}/reports/search-terms", json={"list_id": lid}).json()
        adhoc = cl.post(f"/api/cases/{cid}/reports/search-terms", json={"terms": terms.splitlines()}).json()
        matrix = cl.get(f"/api/cases/{cid}/keyword-matrix", params={"list_id": lid}).json()
    assert len(rep["terms"]) == 22
    for a, b in zip(rep["terms"], adhoc["terms"]):
        assert (a["display"], a["items"], a["hits"], a["unique_items"], a["items_with_family"]) == \
            (b["display"], b["items"], b["hits"], b["unique_items"], b["items_with_family"])
    assert [t["items"] for t in rep["terms"]] == matrix["row_totals"]          # agrees with the keyword matrix
    tot = rep["totals"]
    assert tot["items_any"] <= sum(t["items"] for t in rep["terms"]) and tot["items_any"] <= tot["with_family"]
    for t in rep["terms"]:
        assert 0 <= t["unique_items"] <= t["items"] <= t["items_with_family"] <= tot["with_family"]
        assert sum(x["items"] for x in t["by_custodian"]) == t["items"] == sum(x["items"] for x in t["by_category"])
    rows = {t["display"]: t for t in rep["terms"]}
    assert rows["Silver Harbour"]["items"] > 0 and rows[r"/[A-Z]{3}U\d{7}/"]["is_regex"]
    assert "Sam Okoro" in {x["name"] for x in rows["Telegram"]["by_custodian"]}
