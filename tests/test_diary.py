"""Case diary / examination record (analyser/features/diary.py): append-only entries (triggers), corrections as new
entries, server-side recording time, entry hash chain + audit cross-check, tamper detection, Word/PDF export,
report annex. Synthetic data only."""
from __future__ import annotations

import io
import json
import os
import sqlite3

import pytest
from docx import Document
from fastapi.testclient import TestClient
from pypdf import PdfReader

from analyser.api.app import create_app
from analyser.core import audit_chain as AC
from analyser.features import diary as D
from tests.test_signing import H, small_case


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "data"))
    path, cid = small_case(tmp_path, "Diary Case")
    with TestClient(create_app(str(tmp_path / "ws"))) as cl:
        yield cl, cid, path


def test_entries_chain_corrections_and_tamper(env):
    cl, cid, path = env
    base = f"/api/cases/{cid}/diary"
    con = sqlite3.connect(os.path.join(path, "case.db"))
    iid, vpath, sha = con.execute("SELECT id, vpath, sha256 FROM items WHERE name='ledger.txt'").fetchone()
    con.close()
    r = cl.post(base, json={"kind": "handling", "text": "Received sealed laptop, seal intact.", "evidence_ids": [1]},
                headers=H)
    assert r.status_code == 200, r.text
    e1 = r.json()
    assert e1["author"] == "SI Test Examiner" and e1["refs"]["evidence"][0]["id"] == 1
    e2 = cl.post(base, json={"kind": "observation", "text": "Ledger mentions account 1234.", "item_ids": [iid],
                             "activity_at": "2020-01-01T10:00:00+05:30", "recorded_at": 1}, headers=H).json()
    assert e2["refs"]["items"][0] == {"id": iid, "vpath": vpath, "sha256": sha}
    assert e2["late_entry"] and e2["recorded_at"] != "1970-01-01T00:00:01Z"      # client cannot set recording time
    assert cl.post(base, json={"kind": "correction", "text": "x"}).status_code == 400
    assert cl.post(base, json={"text": ""}).status_code == 400
    assert cl.post(base, json={"text": "x", "item_ids": [999999]}).status_code == 404
    assert cl.post(base, json={"text": "x", "activity_at": "2020-01-01T10:00"}).status_code == 400
    e3 = cl.post(base, json={"text": "Account is 1243, not 1234.", "corrects": e2["id"]}, headers=H).json()
    assert e3["kind"] == "correction" and e3["corrects"] == e2["id"]
    lst = cl.get(base).json()
    assert lst["total"] == 3 and lst["head"]["hash"] == e3["entry_hash"]
    e2now = next(e for e in lst["items"] if e["id"] == e2["id"])
    assert e2now["text"] == "Ledger mentions account 1234." and e2now["corrected_by"] == [e3["id"]]
    assert [e["id"] for e in cl.get(base, params={"item_id": iid}).json()["items"]] == [e2["id"]]
    assert cl.get(base, params={"q": "seal"}).json()["items"][0]["id"] == e1["id"]
    v = cl.get(f"{base}/verify").json()
    assert v["status"] == "ok" and v["entries"] == 3 and v["head_hash"] == e3["entry_hash"]
    con = sqlite3.connect(os.path.join(path, "case.db"))
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("UPDATE diary_entries SET text='changed' WHERE id=?", (e2["id"],))
    with pytest.raises(sqlite3.DatabaseError):
        con.execute("DELETE FROM diary_entries WHERE id=?", (e1["id"],))
    # someone bypasses the triggers: detected by the chain
    con.execute("DROP TRIGGER diary_no_update")
    con.execute("UPDATE diary_entries SET text='changed' WHERE id=?", (e2["id"],))
    con.commit()
    v = D.verify(con)
    assert v["status"] == "broken" and v["breaks"][0]["entry_id"] == e2["id"]
    con.rollback()
    acts = [r[0] for r in con.execute("SELECT action FROM audit WHERE action LIKE 'diary.%'")]
    assert acts.count("diary.entry") == 3
    assert AC.verify(con)["status"] == "ok"
    con.close()


def test_export_word_pdf_and_report_annex(env):
    cl, cid, path = env
    base = f"/api/cases/{cid}/diary"
    cl.post(base, json={"kind": "step", "text": "Imaged drive with write blocker; hash verified.",
                        "evidence_ids": [1]}, headers=H)
    cl.post(base, json={"kind": "note", "text": "गवाह का बयान दर्ज (synthetic Hindi text)"}, headers=H)
    r = cl.post(f"{base}/export", json={"format": "docx", "timezone": "Asia/Kolkata"}, headers=H)
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["declaration_is_placeholder"] and res["chain_status"] == "ok" and res["entries"] == 2
    doc = Document(os.path.join(path, "exports", res["file"]))
    text = "\n".join(p.text for p in doc.paragraphs) + "\n".join(c.text for t in doc.tables for row in t.rows
                                                                  for c in row.cells)
    assert "Imaged drive with write blocker" in text and "PLACEHOLDER" in text and "Asia/Kolkata" in text
    cl.put("/api/court-texts", json={"diary_declaration": "Synthetic examination declaration."})
    r = cl.post(f"{base}/export", json={"format": "pdf"}, headers=H).json()
    pdf = PdfReader(os.path.join(path, "exports", r["file"]))
    ptext = "\n".join(p.extract_text() for p in pdf.pages)
    assert "Synthetic examination declaration." in ptext and not r["declaration_is_placeholder"]
    assert cl.post(f"{base}/export", json={"format": "xlsx"}).status_code == 400
    con = sqlite3.connect(os.path.join(path, "case.db"))
    det = [json.loads(d) for (d,) in con.execute("SELECT detail FROM audit WHERE action='diary.export'")]
    assert det[-1]["sha256"] == r["sha256"]
    con.close()
    from analyser.core.case import Case
    from analyser.features.report_render import build_model, normalise_settings, render
    case = Case(path)
    try:
        m = build_model(case, normalise_settings({"formats": ["html"], "include": {"diary": True}}), 1,
                        1_700_000_000.0, "SI Test")
        sec = next(s for s in m["sections"] if s["anchor"] == "sec-diary")
        assert "Imaged drive" in json.dumps(sec["blocks"], ensure_ascii=False)
        for fmt in ("html", "pdf", "docx"):
            assert render(m, fmt)
        assert not any(s["anchor"] == "sec-qa-review" for s in m["sections"])   # no QA review -> no annex
    finally:
        case.close()
    assert io
