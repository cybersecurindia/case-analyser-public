"""Seed a SYNTHETIC case + threat library for the Threat analysis UI test (tests/ui/threat.spec.js, screenshots).

    ANALYSER_DATA_DIR=<appdata> .venv/bin/python tests/ui/threat_seed.py <workspace>   -> prints "Threat-Demo"

Harmless marker strings only (no malware), random bytes for entropy, a hand-built PE header, the public
Security.evtx test log (tests/fixtures/windows) for Sigma. Runs all four scans once so the page has hits."""
from __future__ import annotations

import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from analyser.core.case import Case  # noqa: E402
from analyser.features import threat as TH  # noqa: E402
from analyser.features import threat_store as store  # noqa: E402
import test_threat as T  # noqa: E402


def seed(ws: str) -> str:
    os.makedirs(ws, exist_ok=True)
    for d in os.listdir(ws):
        if d.startswith("Threat-Demo"):
            shutil.rmtree(os.path.join(ws, d))
    case = Case.create(ws, "Threat Demo", "", "DC Demo")
    db = case.db
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1, 'Laptop', '/src', 0, 'done')")
    db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, is_dir, category) VALUES (1, 1, 'ev1:/', "
               "'Laptop', '', 1, 'Folder')")
    import json
    import random
    rnd = random.Random(42)
    T._add_item(case, 2, "invoice_reader.txt", b"hello " + T.MARKER + b" bye", "Text", mime="text/plain")
    T._add_item(case, 3, "copy_of_invoice_reader.txt", b"hello " + T.MARKER + b" bye", "Text", mime="text/plain")
    T._add_item(case, 4, "vault.bin", bytes(rnd.getrandbits(8) for _ in range(65536)), "Other",
                mime="application/octet-stream")
    T._add_item(case, 5, "photos.zip", b"PK\x03\x04" + bytes(rnd.getrandbits(8) for _ in range(65536)), "Archive",
                mime="application/zip")
    T._add_item(case, 6, "updater.exe", T.tiny_pe(), "Executable", mime="application/x-dosexec")
    T._add_item(case, 7, "Security.evtx", T.evtx_bytes("Security.evtx"), "System", ext="evtx",
                meta={"windows_artifact": "evtx"})
    T._add_item(case, 8, "notes.txt", b"call home to c2.bad-domain.example tonight", "Text", mime="text/plain")
    db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (8, 'notes.txt', "
               "'call home to c2.bad-domain.example tonight', '')")
    db.execute("INSERT INTO entities(id, type, value, display) VALUES (1, 'ip', '203.0.113.66', '203.0.113.66')")
    db.execute("INSERT INTO entity_hits(entity_id, item_id, count) VALUES (1, 2, 1)")
    db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data) VALUES (1, 8, 'web.visit', 'Web', "
               "1700000000, 'Login', ?)", (json.dumps({"url": "https://login.evil-example.net/a"}),))
    db.commit()
    scon = store.connect()
    try:
        for r in scon.execute("SELECT uid FROM rulesets").fetchall():
            scon.execute("DELETE FROM ruleset_versions WHERE ruleset_uid=?", (r[0],))
        scon.execute("DELETE FROM rulesets")
        scon.execute("DELETE FROM ioc_indicators")
        scon.execute("DELETE FROM ioc_lists")
        import uuid
        import time
        now = time.time()
        with store.tx(scon):
            kinds = [("sigma", "Windows logon rules (demo)", {"logon.yml": T.SIGMA_LOGON, "whoami.yml": T.SIGMA_SYSMON})]
            from analyser.features import threat_yara
            if threat_yara.available():
                kinds.insert(0, ("yara", "Demo marker rules", {"marker.yar": T.YARA_RULE}))
            for kind, name, files in kinds:
                uid = uuid.uuid4().hex
                scon.execute("INSERT INTO rulesets(uid, kind, name, enabled, auto_tag, created_at, created_by, "
                             "updated_at, updated_by) VALUES (?,?,?,1,?,?,?,?,?)",
                             (uid, kind, name, f"{kind.upper()} hit" if kind == "yara" else None, now, "DC Demo", now,
                              "DC Demo"))
                TH.add_version(scon, uid, kind, files, "seed", "DC Demo")
            uid = uuid.uuid4().hex
            scon.execute("INSERT INTO ioc_lists(uid, name, source, enabled, created_at, created_by, updated_at, "
                         "updated_by) VALUES (?,?,?,1,?,?,?,?)", (uid, "Campaign IOCs (demo)", "synthetic", now,
                                                                  "DC Demo", now, "DC Demo"))
            TH.import_indicators(scon, uid, "203.0.113.66\nevil-example.net\nbad-domain.example\n" +
                                 T.hashlib.sha256(b"hello " + T.MARKER + b" bye").hexdigest() + "\n",
                                 None, None, "seed", "DC Demo")
    finally:
        scon.close()
    for kind in ("yara", "sigma", "ioc", "entropy"):
        try:
            TH.SCANNERS[kind](case, {"auto_tag": True, "scope": {}}, "DC Demo", "manual")
        except Exception as e:  # noqa: BLE001
            print(f"{kind}: {e}", file=sys.stderr)
    cid = case.id
    case.close()
    return cid


if __name__ == "__main__":
    print(seed(sys.argv[1]))
