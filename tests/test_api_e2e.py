"""End-to-end: create case via API, add a tiny logical folder (real detached ingest process), then examine."""
from __future__ import annotations

import io
import time
import zipfile
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient

ingest = pytest.importorskip("analyser.ingest")
if not hasattr(ingest, "add_evidence"):
    pytest.skip("ingest not implemented", allow_module_level=True)

from analyser.api.app import create_app  # noqa: E402


def make_folder(root):
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "plan.txt").write_text("The cocaine shipment arrives at the harbour on Tuesday. "
                                            "Contact alice@example.test or +44 20 7946 0958.", encoding="utf-8")
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("deep/secret.txt", "bank transfer of 25000 EUR to the offshore account")
    msg = EmailMessage()
    msg["From"] = "Bob <bob@example.test>"
    msg["To"] = "alice@example.test"
    msg["Subject"] = "Invoice for the delivery"
    msg["Date"] = "Tue, 05 Mar 2024 10:00:00 +0000"
    msg["Message-ID"] = "<e2e-1@example.test>"
    msg.set_content("Please pay the invoice. Cash deposit preferred.")
    msg.add_attachment(b"attached invoice text: cocaine payment 5000", maintype="text", subtype="plain",
                       filename="invoice.txt")
    with zipfile.ZipFile(root / "archive.zip", "w") as z:
        z.writestr("inner.zip", inner.getvalue())
        z.writestr("mail/message.eml", msg.as_bytes())


def test_end_to_end_ingest_and_examine(tmp_path):
    src = tmp_path / "evidence"
    make_folder(src)
    app = create_app(str(tmp_path / "ws"))
    with TestClient(app) as client:
        case = client.post("/api/cases", json={"name": "E2E", "examiner": "tester"}).json()
        c = case["id"]
        r = client.post(f"/api/cases/{c}/evidence", json={"path": str(src), "label": "Phone dump",
                                                          "custodian": "Alice"})
        assert r.status_code == 200, r.text
        job_id = r.json()["job_id"]
        end, j = time.time() + 180, None
        while time.time() < end:
            j = client.get(f"/api/cases/{c}/jobs/{job_id}").json()
            if j["status"] in ("done", "failed", "cancelled"):
                break
            time.sleep(0.25)
        assert j and j["status"] == "done", j
        res = client.post(f"/api/cases/{c}/search", json={"q": "cocaine"}).json()
        names = {i["name"] for i in res["items"]}
        assert "plan.txt" in names, res
        res = client.post(f"/api/cases/{c}/search", json={"q": '"bank transfer"'}).json()
        assert res["total"] == 1
        deep = res["items"][0]
        assert deep["archive_depth"] >= 2 and "!/" in deep["vpath"]
        d = client.get(f"/api/cases/{c}/items/{deep['id']}").json()
        assert "inner.zip" in [a["name"] for a in d["ancestors"]]
        body = client.get(f"/api/cases/{c}/items/{deep['id']}/content")
        assert body.status_code == 200 and b"bank transfer" in body.content
        res = client.post(f"/api/cases/{c}/search", json={"q": "cat:email"}).json()
        assert res["total"] >= 1 and res["items"][0]["email"]["subject"] == "Invoice for the delivery"
        kl = client.post(f"/api/cases/{c}/keyword-lists", json={"name": "Drugs", "terms": "cocaine\ncash"}).json()
        end = time.time() + 60
        while time.time() < end:
            jj = client.get(f"/api/cases/{c}/jobs/{kl['job_id']}").json()
            if jj["status"] in ("done", "failed"):
                break
            time.sleep(0.1)
        assert jj["status"] == "done", jj
        lists = client.get(f"/api/cases/{c}/keyword-lists").json()
        assert lists[0]["items"] >= 2
        ov = client.get(f"/api/cases/{c}/overview").json()
        assert ov["totals"]["items"] >= 5
        assert client.get(f"/api/cases/{c}").json()["evidence"][0]["status"] == "done"
