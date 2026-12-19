"""Credential / Wi-Fi / browser / keychain / recovery-key parsers, reached through the real dispatch
(analyser.extract.parsers.windows.run -> os_dispatch). Synthetic fixtures only."""
from __future__ import annotations

import io
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crypto_fixtures as F  # noqa: E402

from analyser.extract.model import AnalyseOptions  # noqa: E402
from analyser.extract.parsers.windows import recovery_keys as RK  # noqa: E402
from analyser.extract.parsers.windows import run as win_run  # noqa: E402

SID = "S-1-5-21-1-2-3-1001"


class _TI:
    def __init__(self, ext="", category="Unknown"):
        self.ext = ext
        self.category = category


def _run(name, data, path, ext="", cat="Unknown"):
    opts = AnalyseOptions()
    opts.logical_path = path
    return win_run(lambda: io.BytesIO(data), name, len(data), _TI(ext, cat), opts)


def _first(r, t):
    assert r is not None, "parser returned None"
    arts = [a for a in r["artifacts"] if a["type"] == t]
    assert arts, f"no {t} in {[a['type'] for a in r['artifacts']]}"
    return arts[0]


def test_recovery_key_text_masked_and_revealed():
    key = "111111-222222-333333-444444-555555-666666-777777-888888"
    txt = F.make_recovery_key_txt("AB5C2D3E-1234-5678-9ABC-DEF012345678", key)
    masked = RK.scan_text(txt.decode(), "BitLocker Recovery Key.txt", include_secrets=False)
    assert len(masked) == 1
    d = masked[0]["data"]
    assert d["key_id"].lower().startswith("ab5c2d3e")
    assert d["recovery_key"].startswith("[secret") and d["key_length"] == len(key)
    revealed = RK.scan_text(txt.decode(), "k.txt", include_secrets=True)
    assert revealed[0]["data"]["recovery_key"] == key
    # no false positive without BitLocker context
    assert RK.scan_text(key, "x.txt", include_secrets=False) == []


def test_bek_startup_key():
    r = _run("{A1}.BEK", b"\x00" * 300, "/media/E/{A1}.BEK", ext="bek")
    a = _first(r, "crypto.recovery_key")
    assert a["data"]["source_kind"] == "bek_file"


def test_masterkey_and_credential_dispatch():
    mkey = os.urandom(64)
    mkdata, guid = F.make_masterkey_file("pw", SID, mkey)
    r = _run(guid, mkdata, f"/Users/bob/AppData/Roaming/Microsoft/Protect/{SID}/{guid}")
    a = _first(r, "crypto.dpapi_masterkey")
    assert a["data"]["guid"] == guid and a["data"]["scope"] == "user"

    cred = F.make_credential_file(mkey, guid, "git:https://x", "bob", "s3cret")
    r = _run("3F8A", cred, "/Users/bob/AppData/Local/Microsoft/Credentials/3F8A")
    a = _first(r, "crypto.credential")
    assert a["data"]["master_key_guid"] == guid
    assert a["data"]["decrypted"] is False           # metadata only at ingest


def test_wifi_profile_metadata():
    r = _run("Home.xml", F.make_wifi_profile("HomeNet", protected=True),
             "/ProgramData/Microsoft/Wlansvc/Profiles/Interfaces/{g}/Home.xml", ext="xml", cat="Data File")
    a = _first(r, "crypto.wifi")
    assert a["data"]["ssid"] == "HomeNet"
    assert a["data"]["authentication"] == "WPA2PSK"
    assert a["data"]["key_present"] and a["data"]["key_protected"]
    assert "secret" not in a["data"] or "DPAPI" in a["data"].get("key_material", "") or \
        a["data"]["key_material"].startswith("[")


def test_local_state_v10_and_v20():
    mkey = os.urandom(64)
    _, guid = F.make_masterkey_file("pw", SID, mkey)
    blob = F.make_blob(mkey, os.urandom(32), guid)
    r = _run("Local State", F.make_local_state(blob),
             "/Users/bob/AppData/Local/Google/Chrome/User Data/Local State", cat="Data File")
    a = _first(r, "crypto.credential")
    assert a["data"]["master_key_guid"] == guid
    assert "v10" in a["data"]["os_crypt_scheme"]
    r2 = _run("Local State", F.make_local_state_v20(),
              "/Users/bob/AppData/Local/Google/Chrome/User Data/Local State", cat="Data File")
    a2 = _first(r2, "crypto.credential")
    assert "v20" in a2["data"]["os_crypt_scheme"]


def test_login_data_sqlite():
    fd, p = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE logins(origin_url TEXT, username_value TEXT, password_value BLOB, "
                "date_created INT, date_last_used INT)")
    con.execute("INSERT INTO logins VALUES(?,?,?,?,?)",
                ("https://mail.example", "alice", b"v10" + b"\x00" * 24, 13350000000000000, 13350000500000000))
    con.execute("INSERT INTO logins VALUES(?,?,?,?,?)",
                ("https://bank.example", "bob", b"v20" + b"\x00" * 24, 13350000000000000, 13350000000000000))
    con.commit()
    con.close()
    data = open(p, "rb").read()
    os.unlink(p)
    r = _run("Login Data", data, "/Users/bob/AppData/Local/Google/Chrome/User Data/Default/Login Data")
    arts = [a for a in r["artifacts"] if a["type"] == "crypto.browser_login"]
    assert len(arts) == 2
    by_user = {a["data"]["username"]: a["data"] for a in arts}
    assert "v10" in by_user["alice"]["password_scheme"]
    assert "unsupported" in by_user["bob"]["password_scheme"]
    assert by_user["alice"]["password_sha256"]           # never the plaintext password


def test_keychain_metadata():
    from analyser.extract.parsers.macos import keychain as K
    blob = F.make_keychain([
        {"service": "com.example.mail", "account": "alice@example", "label": "Mail", "date": "20230115093000Z"},
        {"service": "wifi.HomeNet", "account": "", "label": "AirPort", "date": "20220101000000Z"},
    ])
    r = K.parse(blob, "login.keychain-db")
    assert r is not None
    arts = [a for a in r["artifacts"] if a["type"] == "crypto.credential"]
    assert len(arts) == 2
    assert any("example" in " ".join(a["data"]["attributes"]) for a in arts)
    assert all("not implemented" in a["data"]["password"] for a in arts)   # decryption honestly unsupported
    assert r["meta"]["support_level"] == "partial"
