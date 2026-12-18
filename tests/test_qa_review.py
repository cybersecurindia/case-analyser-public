"""Peer review / QA (analyser/features/qa_review.py): checklist, per-finding verdicts (append-only, history kept),
'changed since review' detection, sign-off freeze, optional DSC signature of the sign-off statement, report annex,
reader-edition allowance. Synthetic data only."""
from __future__ import annotations

import json
import os
import sqlite3

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core import audit_chain as AC
from tests.test_signing import H, PIN, make_pki, pem, small_case, write_pfx

R = {"X-Examiner": "Insp. Reviewer"}


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "data"))
    path, cid = small_case(tmp_path, "QA Case")
    with TestClient(create_app(str(tmp_path / "ws"))) as cl:
        con = sqlite3.connect(os.path.join(path, "case.db"))
        ids = [r[0] for r in con.execute("SELECT id FROM items WHERE is_dir=0 AND name LIKE '%.txt' ORDER BY id")]
        con.close()
        fids = []
        for iid in ids[:2]:
            r = cl.post(f"/api/cases/{cid}/findings", json={"target": {"kind": "item", "item_id": iid},
                                                           "comment": "Relevant document", "significance": "key"},
                        headers=H)
            assert r.status_code == 200, r.text
            fids.append(r.json()["id"])
        yield cl, cid, path, fids, tmp_path


def _answer_all(cl, cid, rid, review):
    for c in review["checklist"]:
        r = cl.post(f"/api/cases/{cid}/qa/reviews/{rid}/checklist", json={"key": c["key"], "answer": "yes"}, headers=R)
        assert r.status_code == 200, r.text
    return r.json()


def test_checklist_template_configurable(env):
    cl, *_ = env
    t = cl.get("/api/qa/checklist").json()
    assert len(t["items"]) >= 5
    r = cl.put("/api/qa/checklist", json={"items": [{"text": "Hashes verified"}, "Report reviewed"]}).json()
    assert [x["key"] for x in r["items"]] == ["item_1", "item_2"]
    assert cl.put("/api/qa/checklist", json={"items": []}).status_code == 400
    assert len(cl.put("/api/qa/checklist", json={"reset": True}).json()["items"]) == len(t["default"])


def test_review_flow_and_report_annex(env):
    cl, cid, path, fids, _ = env
    base = f"/api/cases/{cid}/qa"
    rv = cl.post(f"{base}/reviews", json={"title": "Peer review 1", "designation": "Inspector"}, headers=R)
    assert rv.status_code == 200, rv.text
    rv = rv.json()
    rid = rv["id"]
    assert rv["reviewer"] == "Insp. Reviewer" and [f["id"] for f in rv["findings"]] == fids
    assert rv["counts"]["not_reviewed"] == 2 and not rv["self_review"]
    # verdicts: dispute needs a comment; examiner response does not change status
    assert cl.post(f"{base}/reviews/{rid}/findings/{fids[0]}", json={"verdict": "disputed"}).status_code == 400
    cl.post(f"{base}/reviews/{rid}/findings/{fids[0]}", json={"verdict": "disputed", "comment": "Time zone unclear"},
            headers=R)
    d = cl.post(f"{base}/reviews/{rid}/findings/{fids[0]}", json={"verdict": "response",
                                                                 "comment": "Times are IST, see provenance"},
                headers=H).json()
    f0 = next(f for f in d["findings"] if f["id"] == fids[0])
    assert f0["verdict"] == "disputed" and len(f0["history"]) == 2
    d = cl.post(f"{base}/reviews/{rid}/findings/{fids[0]}", json={"verdict": "verified"}, headers=R).json()
    d = cl.post(f"{base}/reviews/{rid}/findings/{fids[1]}", json={"verdict": "verified"}, headers=R).json()
    assert d["counts"]["verified"] == 2
    st = cl.get(f"{base}/finding-status").json()["items"]
    assert st[str(fids[0])]["verdict"] == "verified" and not st[str(fids[0])]["changed_since_review"]
    # finding changed after verification -> flagged
    r = cl.put(f"/api/cases/{cid}/findings/{fids[1]}", json={"comment": "Edited narrative"}, headers=H)
    assert r.status_code == 200, r.text
    st = cl.get(f"{base}/finding-status").json()["items"]
    assert st[str(fids[1])]["changed_since_review"] is True
    # sign-off guarded: checklist must be complete
    body = {"designation": "Inspector", "conclusion": "approved"}
    assert cl.post(f"{base}/reviews/{rid}/signoff", json=body, headers=R).status_code == 400
    _answer_all(cl, cid, rid, rv)
    assert cl.post(f"{base}/reviews/{rid}/checklist", json={"key": rv["checklist"][0]["key"], "answer": "no"}
                   ).status_code == 400            # "No" needs a comment
    so = cl.post(f"{base}/reviews/{rid}/signoff", json=body, headers=R)
    assert so.status_code == 200, so.text
    so = so.json()
    assert so["review"]["status"] == "signed_off" and not so["dsc_signed"]
    # frozen
    assert cl.post(f"{base}/reviews/{rid}/findings/{fids[0]}", json={"verdict": "verified"}).status_code == 409
    v = cl.get(f"{base}/reviews/{rid}/verify").json()
    assert v["hash_ok"] and v["overall"] == "hash_only"
    con = sqlite3.connect(os.path.join(path, "case.db"))
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("UPDATE qa_finding_verdicts SET verdict='disputed'")
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("UPDATE qa_reviews SET conclusion='not_approved'")
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("DELETE FROM qa_checklist_answers")
    stmt = json.loads(con.execute("SELECT statement FROM qa_reviews").fetchone()[0])
    assert stmt["declaration_is_placeholder"] and "PLACEHOLDER" in stmt["declaration"]
    acts = [r[0] for r in con.execute("SELECT action FROM audit WHERE action LIKE 'qa.%'")]
    assert {"qa.open", "qa.finding", "qa.checklist", "qa.signoff"} <= set(acts)
    assert AC.verify(con)["status"] == "ok"
    con.close()
    # report annex included automatically
    from analyser.core.case import Case
    from analyser.features.report_render import build_model, normalise_settings
    case = Case(path)
    try:
        m = build_model(case, normalise_settings({"formats": ["html"]}), 1, 1_700_000_000.0, "SI Test")
        sec = next(s for s in m["sections"] if s["anchor"] == "sec-qa-review")
        text = json.dumps(sec["blocks"])
        assert "Insp. Reviewer" in text and "Approved" in text and "changed since review" in text
        from analyser.features.report_render import render
        for fmt in ("html", "pdf", "docx"):
            assert render(m, fmt)
        m2 = build_model(case, normalise_settings({"formats": ["html"], "include": {"qa_review": False}}), 1,
                         1_700_000_000.0, "SI Test")
        assert not any(s["anchor"] == "sec-qa-review" for s in m2["sections"])
    finally:
        case.close()


def test_signoff_with_dsc_and_conclusion_rules(env):
    cl, cid, path, fids, tmp = env
    pki = make_pki()
    pfx = write_pfx(pki, str(tmp / "rev.pfx"))
    cl.put("/api/court-texts", json={"qa_signoff_declaration": "Synthetic declaration text for testing."})
    base = f"/api/cases/{cid}/qa"
    rv = cl.post(f"{base}/reviews", json={"finding_ids": [fids[0]]}, headers=H).json()
    rid = rv["id"]
    assert [f["id"] for f in rv["findings"]] == [fids[0]] and rv["self_review"]
    cl.post(f"{base}/reviews/{rid}/findings/{fids[0]}", json={"verdict": "query", "comment": "Source?"}, headers=H)
    _answer_all(cl, cid, rid, rv)
    r = cl.post(f"{base}/reviews/{rid}/signoff", json={"designation": "SI", "conclusion": "approved"}, headers=H)
    assert r.status_code == 400            # open query cannot be "approved"
    body = {"designation": "SI", "conclusion": "approved_with_comments", "comment": "Query to be answered",
            "sign": {"signer": {"kind": "pfx", "path": pfx}, "pin": PIN}}
    r = cl.post(f"{base}/reviews/{rid}/signoff", json=body, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["dsc_signed"] and r.json()["signature_file"] == f"qa-review-{rid}-signoff.json.p7s"
    cl.post("/api/signing/trust", files={"file": ("r.cer", pem(pki["root"]))}, data={"kind": "anchors"})
    cl.post("/api/signing/trust", files={"file": ("i.cer", pem(pki["inter"]))}, data={"kind": "intermediates"})
    v = cl.get(f"{base}/reviews/{rid}/verify").json()
    assert v["overall"] == "valid", v
    v2 = cl.post(f"/api/cases/{cid}/signing/verify", json={"file": f"qa-review-{rid}-signoff.json"}).json()
    assert v2["overall"] == "valid"
    con = sqlite3.connect(os.path.join(path, "case.db"))
    stmt = json.loads(con.execute("SELECT statement FROM qa_reviews WHERE id=?", (rid,)).fetchone()[0])
    assert stmt["declaration"] == "Synthetic declaration text for testing." and not stmt["declaration_is_placeholder"]
    con.close()


def test_reader_strict_allows_review(monkeypatch):
    from analyser import edition
    monkeypatch.setenv(edition.ENV_VAR, "reader")
    monkeypatch.setattr(edition, "READER_CAN_ANNOTATE", False)
    assert edition.refusal("POST", "/api/cases/c1/qa/reviews", lambda c: False) is None
    assert edition.refusal("POST", "/api/cases/c1/qa/reviews/3/findings/7", lambda c: False) is None
    assert edition.refusal("POST", "/api/cases/c1/qa/reviews/3/signoff", lambda c: False) is None
    assert edition.refusal("POST", "/api/cases/c1/qa/reviews/3/signoff", lambda c: True) == edition.READ_ONLY_MESSAGE
    assert edition.refusal("POST", "/api/cases/c1/chronology/facts", lambda c: False) == edition.READER_STRICT_MESSAGE
