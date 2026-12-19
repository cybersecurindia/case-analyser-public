"""Documents activity view end to end: a synthetic logical export with document artifacts is ingested with the CLI
and listed through GET /api/cases/{c}/documents/activity."""
from __future__ import annotations

import pathlib
import subprocess
import sys

import pytest

from tests import doc_artifacts_synth as S
from tests.test_document_artifacts import GUID, ntuser_docs

U = "Users/ravi"


def build(dest: pathlib.Path) -> pathlib.Path:
    tmp = dest.parent / (dest.name + "_tmp")
    tmp.mkdir()
    files = {
        f"{U}/NTUSER.DAT": ntuser_docs(),
        f"{U}/AppData/Local/Packages/Microsoft.MicrosoftStickyNotes_8wekyb3d8bbwe/LocalState/plum.sqlite":
            S.plum_sqlite(tmp / "plum.sqlite"),
        f"{U}/AppData/Local/Packages/Microsoft.WindowsNotepad_8wekyb3d8bbwe/LocalState/TabState/{GUID}.bin":
            S.tabstate("unsaved draft: meet at depot"),
        f"{U}/AppData/Roaming/Notepad++/session.xml": S.npp_session(),
        f"{U}/AppData/Roaming/Notepad++/backup/new 1@2024-03-05_101010": b"npp unsaved text",
        f"{U}/Documents/~$port.docx": S.owner_file("Ravi Kumar"),
        f"{U}/AppData/Roaming/LibreOffice/4/user/registrymodifications.xcu": S.XCU,
    }
    for rel, b in files.items():
        p = dest / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b)
    return dest


@pytest.fixture(scope="module")
def doc_case(tmp_path_factory):
    root = pathlib.Path(__file__).resolve().parents[1]
    src = build(tmp_path_factory.mktemp("docsrc"))
    ws = tmp_path_factory.mktemp("doc_ws")

    def cli(*args):
        r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=root, capture_output=True, text=True,
                           timeout=900)
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
        return r.stdout
    cid = cli("create-case", "--workspace", str(ws), "--name", "Doc artifacts").strip().splitlines()[-1]
    cli("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src), "--custodian", "Test", "--no-ocr")
    return str(ws), cid


def test_documents_activity(doc_case):
    from fastapi.testclient import TestClient
    from analyser.api.app import create_app
    ws, cid = doc_case
    with TestClient(create_app(ws)) as cl:
        r = cl.get(f"/api/cases/{cid}/documents/activity", params={"page_size": 500}).json()
        src = {f["value"]: f["count"] for f in r["facets"]["source"]}
        assert src.get("Notes") == 2 and src.get("Unsaved / recovered") == 2 and src.get("Owner files") == 1
        assert src.get("Recent documents", 0) >= 10 and src.get("Office / registry MRU", 0) >= 1
        apps = {x["app"] for x in r["rows"]}
        assert {"WordPad", "Notepad++", "LibreOffice / OpenOffice", "Microsoft Sticky Notes"} <= apps
        ts = [x["ts"] for x in r["rows"] if x["ts"]]
        assert ts == sorted(ts, reverse=True)
        u = cl.get(f"/api/cases/{cid}/documents/activity", params={"unsaved": True}).json()
        assert u["total"] == 2 and all(x["unsaved"] for x in u["rows"])
        assert any(x["label"] == "UNSAVED BUFFER" and "depot" in (x["preview"] or "") for x in u["rows"])
        q = cl.get(f"/api/cases/{cid}/documents/activity", params={"q": "invoice.pdf"}).json()
        assert q["total"] >= 1 and q["rows"][0]["app"].startswith("Acrobat Reader")
        assert cl.get(f"/api/cases/{cid}/documents/activity", params={"source": "nope"}).status_code == 400
        s = cl.get(f"/api/cases/{cid}/search", params={"q": "depot"})
        if s.status_code == 200:
            assert "depot" in s.text
