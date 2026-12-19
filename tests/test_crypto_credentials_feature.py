"""Encryption & Credentials feature (analyser/features/crypto_credentials.py): anti-forensics correlation,
recovery-key text scan, the read endpoints and the two audited examiner actions. Synthetic case only."""
from __future__ import annotations

import hashlib
import json
import os
import sys

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crypto_fixtures as F  # noqa: E402

from analyser.api.app import create_app  # noqa: E402
from analyser.core.case import Case  # noqa: E402
from analyser.features import crypto_credentials as CC  # noqa: E402

H = {"X-Examiner": "Examiner Crypto"}
SID = "S-1-5-21-5-6-7-1001"
PW = "LawfulCasePassword1"
RKEY = "123456-654321-111111-222222-333333-444444-555555-666666"
RKEY_ID = "AB5C2D3E-1234-5678-9ABC-DEF012345678"


def _put(case, item_id, name, data, vpath, status="ok", ext="", mime="application/octet-stream", cat="Data File",
         content=None):
    sha = hashlib.sha256(data).hexdigest()
    case.cas.put_bytes(data, sha)
    case.db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, size, mime, category, sha256, stored, "
                    "status, meta) VALUES (?,1,?,?,?,?,?,?,?,1,?,?)",
                    (item_id, vpath, name, ext, len(data), mime, cat, sha, status, json.dumps({})))
    if content is not None:
        case.db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)",
                        (item_id, name, content, ""))
    return sha


def _art(case, item_id, typ, data, title="x", cat="Data File", ts=None, locator=None):
    return case.db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data, locator) "
                           "VALUES (?,?,?,?,?,?,?)",
                           (item_id, typ, cat, ts, title, json.dumps(data), locator)).lastrowid


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws = tmp_path_factory.mktemp("crypto_ws")
    c = Case.create(str(ws), "Crypto Case", examiner="DC Test")
    db = c.db
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status, options) VALUES "
               "(1, 'PC', '/n', 1, 'done', ?)", (json.dumps({"include_secrets": True}),))
    # presence artifacts -> anti-forensics correlation
    _put(c, 10, "placeholder", b"x", "ev1:/p")
    _art(c, 10, "win.program.installed", {"source": "registry", "name": "VeraCrypt 1.26", "publisher": "IDRIX"},
         "VeraCrypt 1.26")
    _art(c, 10, "win.program.installed", {"source": "registry", "name": "CCleaner", "publisher": "Piriform"},
         "CCleaner")
    _art(c, 10, "win.prefetch", {"source": "prefetch", "exe": "TOR.EXE", "runs": 4}, "Program executed (Prefetch): TOR.EXE",
         ts=1700000000.0)
    _art(c, 10, "win.prefetch", {"source": "prefetch", "exe": "SDELETE64.EXE"}, "sdelete")
    # recovery key inside an item's extracted text (e.g. a PDF/printout) -> scanned at finalise
    _put(c, 20, "keybackup.pdf", b"%PDF-1.4 fake", "ev1:/docs/keybackup.pdf", ext="pdf", mime="application/pdf",
         cat="PDF", content=F.make_recovery_key_txt(RKEY_ID, RKEY).decode())
    # DPAPI master key + a Credential Manager file in CAS, with metadata artifacts
    mkey = os.urandom(64)
    mkdata, guid = F.make_masterkey_file(PW, SID, mkey)
    _put(c, 30, guid, mkdata, f"ev1:/Users/bob/AppData/Roaming/Microsoft/Protect/{SID}/{guid}")
    _art(c, 30, "crypto.dpapi_masterkey", {"source": "dpapi", "kind": "dpapi_masterkey", "guid": guid, "sid": SID,
                                           "scope": "user"}, f"DPAPI master key {guid}")
    cred = F.make_credential_file(mkey, guid, "Domain:target=example.com", "bob", "SuperSecretPw")
    _put(c, 31, "3F8A", cred, "ev1:/Users/bob/AppData/Local/Microsoft/Credentials/3F8A")
    _art(c, 31, "crypto.credential", {"source": "credential_manager", "kind": "credential_manager",
                                      "master_key_guid": guid, "description": "Local Credential Data",
                                      "decrypted": False}, "Credential Manager entry")
    # an encrypted document, for the unified encrypted-files list
    _put(c, 40, "secret.pdf", b"%PDF enc", "ev1:/secret.pdf", status="encrypted", ext="pdf",
         mime="application/pdf", cat="PDF")
    db.execute("UPDATE items SET status_detail='Encrypted PDF (needs password)' WHERE id=40")
    db.commit()

    CC.correlate_tools(c, "finalise")
    CC.scan_recovery_keys(c, "finalise")
    db.commit()
    cid = os.path.basename(c.path)[:-len(".case")]
    c.close()
    with TestClient(create_app(str(ws))) as client:
        yield {"client": client, "c": cid, "guid": guid}


def api(env, method, path, expect=200, **kw):
    kw.setdefault("headers", H)
    r = env["client"].request(method, f"/api/cases/{env['c']}{path}", **kw)
    assert r.status_code == expect, (method, path, r.status_code, r.text[:600])
    return r.json()


def test_summary_and_tools(env):
    s = api(env, "GET", "/crypto/summary")
    assert s["counts"].get("crypto.recovery_key", 0) >= 1
    assert s["anti_forensics"]["total"] >= 3
    cats = s["anti_forensics"]["by_category"]
    all_tools = [t for lst in cats.values() for t in lst]
    assert "VeraCrypt" in all_tools and "CCleaner" in all_tools
    assert s["encrypted_files"]["items"] == 1

    t = api(env, "GET", "/crypto/tools")
    names = {x["tool"] for x in t["tools"]}
    assert {"VeraCrypt", "CCleaner", "Tor Browser", "SDelete"} <= names
    vc = next(x for x in t["tools"] if x["tool"] == "VeraCrypt")
    assert "installed" in vc["evidence_of"]
    assert "investigative aid" in vc["disclaimer"].lower()


def test_recovery_keys_revealed_when_include_secrets(env):
    rk = api(env, "GET", "/crypto/recovery-keys")
    assert len(rk["recovery_keys"]) >= 1
    k = rk["recovery_keys"][0]
    assert k["key_id"].lower().startswith("ab5c2d3e")
    assert k["recovery_key"] == RKEY            # include_secrets was set on the evidence
    assert not k["in_unlock_store"]


def test_use_recovery_key_action_audited(env):
    rk = api(env, "GET", "/crypto/recovery-keys")
    aid = rk["recovery_keys"][0]["artifact_id"]
    res = api(env, "POST", f"/crypto/recovery-keys/{aid}/use", json={"note": "match drive C:"})
    assert res["ok"] and res["value_stored"] is True
    rk2 = api(env, "GET", "/crypto/recovery-keys")
    assert rk2["recovery_keys"][0]["in_unlock_store"] is True
    # idempotent: using again does not error
    api(env, "POST", f"/crypto/recovery-keys/{aid}/use", json={})


def test_encrypted_files_list(env):
    ef = api(env, "GET", "/crypto/encrypted-files")
    assert ef["total"] == 1
    f = ef["files"][0]
    assert f["ext"] == "pdf" and "password" in f["how_to_open"].lower()
    assert "PDF" in ef["facets"] or "pdf" in ef["facets"]


def test_decrypt_credential_with_password(env):
    creds = api(env, "GET", "/crypto/credentials")
    cm = next(x for x in creds["credentials"] if x["data"].get("kind") == "credential_manager")
    aid = cm["artifact_id"]
    # wrong password -> ok False
    bad = api(env, "POST", "/crypto/decrypt", json={"artifact_id": aid, "password": "nope", "reveal": True})
    assert bad["ok"] is False
    # correct password + reveal (include_secrets on evidence) -> plaintext fields
    good = api(env, "POST", "/crypto/decrypt", json={"artifact_id": aid, "password": PW, "reveal": True})
    assert good["ok"] is True
    res = good["result"]
    assert res.get("username") == "bob"
    assert res.get("target_name", "").startswith("Domain:target=example.com") or res.get("target_name")
    assert res["secret"]["value"] == "SuperSecretPw"


def test_decrypt_masks_without_reveal(env):
    creds = api(env, "GET", "/crypto/credentials")
    cm = next(x for x in creds["credentials"] if x["data"].get("kind") == "credential_manager")
    good = api(env, "POST", "/crypto/decrypt", json={"artifact_id": cm["artifact_id"], "password": PW})
    assert good["ok"] is True
    assert good["result"]["secret"]["value"].startswith("[masked")
    assert good["result"]["secret"]["sha256"]


def test_audit_trail_records_actions(env):
    rows = api(env, "GET", "/audit", params={"action": "crypto."})
    actions = {a["action"] for a in rows["items"]}
    assert any(a.startswith("crypto.") for a in actions), actions
    assert "crypto.decrypt" in actions
    assert "crypto.recovery_key_added_to_unlock_store" in actions
