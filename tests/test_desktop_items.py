"""Case Examiner desktop save endpoints: native item → chosen path, report → chosen path."""
from __future__ import annotations

import hashlib
import os

from fastapi.testclient import TestClient

from analyser.api.app import create_app
from test_api import C, build_case


def _client(tmp_path):
    ws = str(tmp_path / "ws")
    path = build_case(ws, str(tmp_path / "src"))
    return TestClient(create_app(ws)), path


def test_save_native_and_audit(tmp_path):
    client, case_path = _client(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    with client:
        native = client.get(f"/api/cases/{C}/items/5/content").content
        dst = str(out / "invoice copy.pdf")
        r = client.post(f"/api/cases/{C}/items/5/save", json={"dst": dst}, headers={"X-Examiner": "DS Kerr"})
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["path"] == os.path.abspath(dst) and j["bytes"] == len(native) and j["verified"] is True
        with open(dst, "rb") as f:
            data = f.read()
        assert data == native and j["sha256"] == hashlib.sha256(data).hexdigest()
        assert not [x for x in os.listdir(out) if x.endswith(".part")]
        audit = client.get(f"/api/cases/{C}/audit", params={"action": "item.export"}).json()["items"]
        assert audit and audit[0]["actor"] == "DS Kerr" and audit[0]["detail"]["dst"] == os.path.abspath(dst)

        # validation: relative path, missing folder, folder as target, inside the case folder
        for bad in ("relative.pdf", str(out / "missing" / "x.pdf"), str(out), os.path.join(case_path, "x.pdf")):
            r = client.post(f"/api/cases/{C}/items/5/save", json={"dst": bad})
            assert r.status_code == 400, (bad, r.text)
        # case exports/ folder is allowed
        os.makedirs(os.path.join(case_path, "exports"), exist_ok=True)
        r = client.post(f"/api/cases/{C}/items/5/save", json={"dst": os.path.join(case_path, "exports", "n.pdf")})
        assert r.status_code == 200, r.text
        # folders and missing natives
        assert client.post(f"/api/cases/{C}/items/1/save", json={"dst": str(out / "d")}).status_code == 404
        assert client.post(f"/api/cases/{C}/items/9999/save", json={"dst": str(out / "e")}).status_code == 404


def test_save_report(tmp_path):
    client, _ = _client(tmp_path)
    with client:
        t = client.post(f"/api/cases/{C}/tags", json={"name": "Relevant"}).json()
        client.post(f"/api/cases/{C}/tag-items", json={"tag_id": t["id"], "item_ids": [5, 8]})
        dst = str(tmp_path / "report.html")
        r = client.post(f"/api/cases/{C}/report/save", json={"dst": dst, "tag_id": t["id"], "title": "Interim"})
        assert r.status_code == 200, r.text
        html = open(dst, encoding="utf-8").read()
        assert "Interim" in html and "invoice.pdf" in html
        assert r.json()["bytes"] == len(html.encode("utf-8"))
        assert client.post(f"/api/cases/{C}/report/save", json={"dst": dst, "tag_id": 999}).status_code == 404
        assert client.post(f"/api/cases/{C}/report/save", json={"dst": "x.html"}).status_code == 400
