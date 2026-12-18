"""File provenance graph (analyser/features/connections_provenance.py): rules, confidence, index, story, report.
Synthetic case only: rows are inserted directly (no real personal data)."""
from __future__ import annotations

import base64
import json
import os
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import connections_provenance as CP

SHA = "ab" * 32
SHA_EXE = "cd" * 32
SHA1_EXE = "ef" * 20
T0 = 1_700_000_000.0         # 2023-11-14


def _ev(case, label):
    cur = case.db.execute("INSERT INTO evidence(label, source_root, added_at, status) VALUES (?,?,?, 'done')",
                          (label, f"/synthetic/{label}", T0 + 30 * 86400))
    return cur.lastrowid


def _item(case, ev, vpath, name, parent=None, size=None, sha=None, sha1=None, is_dir=0, ctime=None, mtime=None,
          atime=None, doc_time=None, category="Document", fs_path=None, stream=None, mft=None, fn=None, deleted=0,
          text=None):
    cur = case.db.execute(
        "INSERT INTO items(evidence_id, parent_id, vpath, name, ext, is_dir, size, category, ctime, mtime, atime, "
        "doc_time, sha256, sha1) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ev, parent, vpath, name, name.rsplit(".", 1)[-1].lower() if "." in name else "", is_dir, size, category,
         ctime, mtime, atime, doc_time, sha, sha1))
    iid = cur.lastrowid
    if fs_path is not None:
        fn = fn or {}
        case.db.execute("INSERT INTO fs_meta(item_id, volume_id, fs_type, deleted, mft_entry, mft_sequence, fn_created, "
                        "fn_modified, fn_accessed, fn_changed, changed, stream, fs_path) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (iid, "p1", "ntfs", deleted, (mft or (None, None))[0], (mft or (None, None))[1],
                         fn.get("B"), fn.get("M"), fn.get("A"), fn.get("C"), mtime, stream, fs_path))
    if text is not None:
        case.db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)", (iid, name, text, ""))
    return iid


def _art(case, item, atype, ts, title, data, cat="Data File"):
    cur = case.db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data) VALUES (?,?,?,?,?,?)",
                          (item, atype, cat, ts, title, json.dumps(data)))
    return cur.lastrowid


def build_case(tmp_path) -> dict:
    case = Case.create(str(tmp_path), "Provenance synthetic")
    ids: dict = {}
    pc = _ev(case, "PC-01 disk image")
    usb = _ev(case, "USB stick image")
    ids["pc"], ids["usb"] = pc, usb
    root = _item(case, pc, "ev1:/", "", is_dir=1, category="Folder")
    dl = _item(case, pc, "ev1:/Users/ravi/Downloads", "Downloads", parent=root, is_dir=1, category="Folder",
               fs_path="/Users/ravi/Downloads", ctime=T0 - 86400 * 300, mtime=T0)
    f = _item(case, pc, "ev1:/Users/ravi/Downloads/plan.docx", "plan.docx", parent=dl, size=1234, sha=SHA,
              ctime=T0, mtime=T0 + 60, atime=T0 + 3600, fs_path="/Users/ravi/Downloads/plan.docx", mft=(4242, 3),
              fn={"B": T0, "M": T0, "A": T0, "C": T0})
    ids["file"] = f
    zone_txt = ("[ZoneTransfer]\r\nZoneId=3\r\nReferrerUrl=https://portal.example.test/files\r\n"
                "HostUrl=https://files.example.test/plan.docx\r\n")
    ids["zone"] = _item(case, pc, "ev1:/Users/ravi/Downloads/plan.docx:Zone.Identifier", "plan.docx:Zone.Identifier",
                        parent=f, size=len(zone_txt), fs_path="/Users/ravi/Downloads/plan.docx:Zone.Identifier",
                        stream="Zone.Identifier", text=zone_txt, category="Text")
    hist = _item(case, pc, "ev1:/Users/ravi/AppData/Chrome/History", "History", parent=root, size=9000,
                 sha="11" * 32, category="Database", fs_path="/Users/ravi/AppData/Chrome/History")
    ids["download"] = _art(case, hist, "web.download", T0 - 5, "plan.docx",
                           {"target_path": r"C:\Users\ravi\Downloads\plan.docx", "url":
                            "https://files.example.test/plan.docx", "total_bytes": 1234, "browser": "Chrome"},
                           "Web History")
    ids["visit"] = _art(case, hist, "web.visit", T0 - 30, "Files portal",
                        {"url": "https://files.example.test/plan.docx", "browser": "Chrome"}, "Web History")
    lnkf = _item(case, pc, "ev1:/Users/ravi/Recent/plan.lnk", "plan.lnk", parent=root, size=900, sha="22" * 32,
                 fs_path="/Users/ravi/AppData/Roaming/Microsoft/Windows/Recent/plan.lnk")
    ids["lnk_c"] = _art(case, lnkf, "win.lnk", T0 + 3600, r"Shortcut: C:\Users\ravi\Downloads\plan.docx",
                        {"target_path": r"C:\Users\ravi\Downloads\plan.docx", "local_path":
                         r"C:\Users\ravi\Downloads\plan.docx", "target_size": 1234, "drive_type": "fixed",
                         "volume_serial": "0000-1111", "lnk_name": "plan.lnk",
                         "ts_basis": "target accessed time recorded in the shortcut"})
    lnke = _item(case, pc, "ev1:/Users/ravi/Recent/plan (2).lnk", "plan (2).lnk", parent=root, size=901,
                 sha="23" * 32, fs_path="/Users/ravi/AppData/Roaming/Microsoft/Windows/Recent/plan (2).lnk")
    ids["lnk_e"] = _art(case, lnke, "win.lnk", T0 + 2 * 86400, r"Shortcut: E:\work\plan.docx",
                        {"target_path": r"E:\work\plan.docx", "local_path": r"E:\work\plan.docx", "target_size": 1234,
                         "drive_type": "removable", "volume_serial": "1A2B-3C4D", "volume_label": "SANDISK",
                         "lnk_name": "plan (2).lnk", "ts_basis": "target accessed time recorded in the shortcut"})
    hive = _item(case, pc, "ev1:/Windows/System32/config/SOFTWARE", "SOFTWARE", parent=root, size=5000,
                 sha="33" * 32, fs_path="/Windows/System32/config/SOFTWARE", category="Data File")
    ids["wpd"] = _art(case, hive, "win.mounted_device", T0 + 2 * 86400 - 100, "Portable device: SANDISK",
                      {"kind": "portable_device", "friendly_name": "SANDISK", "serial": "AA0012345"})
    sysh = _item(case, pc, "ev1:/Windows/System32/config/SYSTEM", "SYSTEM", parent=root, size=5000, sha="34" * 32,
                 fs_path="/Windows/System32/config/SYSTEM", category="Data File")
    ids["usbrec"] = _art(case, sysh, "win.usb", T0 + 86400, "USB device: SanDisk Cruzer (serial AA0012345) → E:",
                         {"serial": "AA0012345", "friendly_name": "SanDisk Cruzer", "vendor": "SanDisk",
                          "first_connected": "2023-11-15T22:13:20Z", "last_connected": "2023-11-16T22:13:20Z",
                          "drive_letters": ["E:"]}, "Log")
    ntuser = _item(case, pc, "ev1:/Users/ravi/NTUSER.DAT", "NTUSER.DAT", parent=root, size=5000, sha="35" * 32,
                   fs_path="/Users/ravi/NTUSER.DAT", category="Data File")
    ids["mru"] = _art(case, ntuser, "win.mru", T0 + 4000, "Recent document: plan.docx",
                      {"kind": "RecentDocs", "name": "plan.docx", "mru_position": 0})
    ids["bag"] = _art(case, ntuser, "win.shellbag", T0 - 50, r"Folder accessed (ShellBag): Downloads",
                      {"path": r"My Computer\C:\Users\ravi\Downloads"})
    usnf = _item(case, pc, "ev1:/$Extend/$UsnJrnl:$J", "$UsnJrnl:$J", parent=root, size=5000, sha="36" * 32,
                 fs_path="/$Extend/$UsnJrnl:$J", category="Log")
    ids["usn"] = _art(case, usnf, "win.usn", T0 + 1, "File created (USN journal): plan.docx",
                      {"file_name": "plan.docx", "action": "created", "mft_entry": 4242, "mft_sequence": 3}, "Log")
    # an executable with Amcache SHA-1
    exe = _item(case, pc, "ev1:/Users/ravi/Downloads/tool.exe", "tool.exe", parent=dl, size=50000, sha=SHA_EXE,
                sha1=SHA1_EXE, ctime=T0 + 100, mtime=T0 + 100, fs_path="/Users/ravi/Downloads/tool.exe",
                category="Executable")
    ids["exe"] = exe
    amf = _item(case, pc, "ev1:/Windows/AppCompat/Programs/Amcache.hve", "Amcache.hve", parent=root, size=5000,
                sha="37" * 32, fs_path="/Windows/AppCompat/Programs/Amcache.hve", category="Data File")
    ids["amcache"] = _art(case, amf, "win.amcache", T0 + 200, f"Amcache: tool.exe (SHA-1 {SHA1_EXE})",
                          {"path": r"c:\users\ravi\downloads\tool.exe", "name": "tool.exe", "sha1": SHA1_EXE,
                           "size": 50000}, "Executable")
    # the copy on the USB stick image
    uroot = _item(case, usb, "ev2:/", "", is_dir=1, category="Folder")
    ids["copy_usb"] = _item(case, usb, "ev2:/work/plan.docx", "plan.docx", parent=uroot, size=1234, sha=SHA,
                            ctime=T0 + 2 * 86400 - 50, mtime=T0 + 60, fs_path="/work/plan.docx")
    # sent as an e-mail attachment (logical PST member)
    mail = _item(case, usb, "ev2:/mail.pst!/Inbox/1.eml", "1.eml", parent=uroot, size=4000, sha="44" * 32,
                 category="Email", doc_time=T0 + 3 * 86400)
    case.db.execute("INSERT INTO emails(item_id, subject, from_addr, to_addrs, sent_at) VALUES (?,?,?,?,?)",
                    (mail, "Plan for review", "ravi@example.test", json.dumps(["amit@example.test"]), T0 + 3 * 86400))
    ids["mail"] = mail
    ids["att"] = _item(case, usb, "ev2:/mail.pst!/Inbox/1.eml!/plan.docx", "plan.docx", parent=mail, size=1234,
                       sha=SHA)
    # shared on WhatsApp (media hash)
    chatdb = _item(case, usb, "ev2:/msgstore.db", "msgstore.db", parent=uroot, size=8000, sha="55" * 32,
                   category="Database")
    ids["chat"] = _art(case, chatdb, "chat.message", T0 + 4 * 86400, "Ravi: [attachment] plan.docx",
                       {"app": "WhatsApp", "chat": "Project", "sender": "+919800000001", "direction": "outgoing",
                        "attachment": "plan.docx", "media_sha256_b64": base64.b64encode(bytes.fromhex(SHA)).decode()},
                       "Chat")
    # an unrelated file of the same name with another size: never linked
    ids["other"] = _item(case, usb, "ev2:/old/plan.docx", "plan.docx", parent=uroot, size=999, sha="66" * 32)
    # identifiers
    eid = case.db.execute("INSERT INTO entities(type, value, display) VALUES ('phone', '+919800000001', "
                          "'+91 98000 00001')").lastrowid
    case.db.execute("INSERT INTO entity_hits(entity_id, item_id, count) VALUES (?,?,2)", (eid, mail))
    case.db.execute("INSERT INTO comms(item_id, artifact_id, channel, sender, recipient, ts) VALUES (?,?,?,?,?,?)",
                    (chatdb, ids["chat"], "chat", "+919800000001", "+919800000002", T0 + 4 * 86400))
    ids["entity"] = eid
    case.db.commit()
    ids["case"] = case
    return ids


@pytest.fixture()
def env(tmp_path):
    ids = build_case(tmp_path)
    yield ids
    ids["case"].close()


def _edges(res):
    return {(e["source"], e["target"]): e for e in res["edges"]}


def _find(res, node_id):
    return [e for e in res["edges"] if node_id in (e["source"], e["target"])]


def test_normalisation():
    assert CP.norm_path(r"C:\Users\A\x.docx") == ("/users/a/x.docx", "C")
    assert CP.norm_path(r"\VOLUME{01d5a1b2c3d4e5f6-1234abcd}\USERS\A\X.EXE") == ("/users/a/x.exe", None)
    assert CP.norm_path(r"\Device\HarddiskVolume3\Windows\x.exe") == ("/windows/x.exe", None)
    assert CP.norm_path(r"My Computer\E:\Secret") == ("/secret", "E")
    assert CP.norm_path(r"\\server\share\a.txt") == (None, None)
    assert CP.norm_path("https://x.test/a") == (None, None)
    assert CP.norm_path("a.txt") == (None, None)
    assert CP.parse_zone("[ZoneTransfer]\nZoneId=3\nHostUrl=https://h.test/a")["HostUrl"] == "https://h.test/a"
    assert CP.b64_to_hex(base64.b64encode(bytes.fromhex(SHA)).decode()) == SHA
    k = dict(CP.keys_for("win.lnk", {"local_path": r"E:\w\a.pdf", "target_size": 10, "volume_label": "X"}))
    assert {"path:/w/a.pdf", "namesize:a.pdf|10", "drive:E", "vlabel:x"} <= set(k)


def test_index_build_and_status(env):
    case = env["case"]
    st = CP.status(case.db)
    assert st["built"] is False and st["stale"]
    res = CP.build_index(case)
    case.db.commit()
    assert res["full"] and res["keys"] > 10 and res["zone_streams"] == 1
    st = CP.status(case.db)
    assert st["built"] and not st["stale"]
    keys = {r[0] for r in case.db.execute("SELECT key FROM conn_keys")}
    assert "url:https://files.example.test/plan.docx" in keys and f"sha256:{SHA}" in keys
    assert f"sha1:{SHA1_EXE}" in keys and "mft:4242-3" in keys and "vlabel:sandisk" in keys
    # incremental: a new record is picked up without a full rebuild
    _art(case, env["file"], "win.recycle", T0 + 9e5, "Deleted", {"original_path": r"C:\x\gone.txt", "size": 5})
    case.db.commit()
    assert CP.status(case.db)["stale"]
    res2 = CP.build_index(case)
    assert not res2["full"] and res2["artifacts_scanned"] == 1
    # a removed record forces a full rebuild
    case.db.execute("DELETE FROM artifacts WHERE id = ?", (env["visit"],))
    case.db.commit()
    assert "removed" in CP.status(case.db)["reason"]
    assert CP.build_index(case)["full"]


def _check_shape(res):
    ids = [n["id"] for n in res["nodes"]]
    assert len(ids) == len(set(ids))
    s = set(ids)
    for e in res["edges"]:
        assert e["source"] in s and e["target"] in s and e["source"] != e["target"]
        assert e["confidence"] in ("high", "medium", "low") and e["rule"] in CP.RULES
        assert CP.RULES[e["rule"]][1] == e["confidence"] or e["rule"] in ("full_path", "mft_reference")


@pytest.mark.parametrize("indexed", [True, False])
def test_item_provenance(env, indexed):
    case = env["case"]
    if indexed:
        CP.build_index(case)
        case.db.commit()
    res = CP.compute_item(case, env["file"])
    _check_shape(res)
    E = _edges(res)
    f = f"item:{env['file']}"
    # downloaded: record names the path (same evidence) -> full_path high
    e = E[(f"artifact:{env['download']}", f)]
    assert e["kind"] == "downloaded" and e["rule"] == "full_path" and e["confidence"] == "high"
    # the download URL and the Zone.Identifier HostUrl meet in one URL node
    url = "url:https://files.example.test/plan.docx"
    assert (f"artifact:{env['download']}", url) in E and (f"item:{env['zone']}", url) in E
    assert E[(f, f"item:{env['zone']}")]["rule"] == "zone_identifier"
    assert E[(f"artifact:{env['visit']}", url)]["rule"] == "url"
    assert ("url:https://portal.example.test/files" in {n["id"] for n in res["nodes"]})
    # LNK on C: path match high; LNK on E: name+size only (medium) -> volume -> USB device by label (medium)
    assert E[(f, f"artifact:{env['lnk_c']}")]["rule"] == "full_path"
    assert E[(f, f"artifact:{env['lnk_e']}")]["rule"] == "name_size"
    assert E[(f, f"artifact:{env['lnk_e']}")]["confidence"] == "medium"
    # a medium-linked shortcut still shows its own volume -> USB device (each edge with its own rule)
    assert E[("volume:1A2B-3C4D", "device:aa0012345")]["confidence"] == "medium"
    # but files reached through medium links are never expanded: the unrelated same-name file stays out
    # copies: USB image copy, e-mail attachment (-> e-mail), chat media hash
    assert E[(f, f"item:{env['copy_usb']}")]["rule"] == "sha256"
    assert E[(f, f"item:{env['att']}")]["rule"] == "sha256"
    assert E[(f"item:{env['att']}", f"item:{env['mail']}")]["kind"] == "attachment_of"
    assert E[(f, f"artifact:{env['chat']}")]["rule"] == "media_hash"
    # USN by MFT reference, RecentDocs by name only (low), ShellBag folder (medium)
    assert E[(f, f"artifact:{env['usn']}")]["rule"] == "mft_reference"
    assert E[(f, f"artifact:{env['mru']}")]["confidence"] == "low"
    assert E[(f, f"artifact:{env['bag']}")]["rule"] == "parent_folder"
    # the unrelated same-name file is not linked; nodes never merged
    assert f"item:{env['other']}" not in {n["id"] for n in res["nodes"]}
    # story: dated steps in time order
    ts = [s["ts"] for s in res["story"] if s["ts"]]
    assert ts == sorted(ts)
    txt = res["story_text"]
    assert txt.index("Downloaded from https://files.example.test/plan.docx") < txt.index("Opened")
    assert "Attached to e-mail 'Plan for review'" in txt and "WhatsApp" in txt
    assert "possible match" in txt          # weak links are hedged
    if not indexed:
        assert any("scanned live" in n for n in res["notes"])


def test_min_confidence_and_determinism(env):
    case = env["case"]
    CP.build_index(case)
    a = CP.compute_item(case, env["file"])
    b = CP.compute_item(case, env["file"])
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    hi = CP.compute_item(case, env["file"], min_confidence="high")
    assert hi["edges"] and all(e["confidence"] == "high" for e in hi["edges"])
    lim = CP.compute_item(case, env["file"], limit=4)
    assert len(lim["nodes"]) <= 4 and lim["truncated"]


def test_artifact_root_lnk_to_usb_device(env):
    case = env["case"]
    CP.build_index(case)
    res = CP.compute_artifact(case, env["lnk_e"])
    _check_shape(res)
    ids = {n["id"] for n in res["nodes"]}
    # the shortcut's volume and the USB device it was on (label match: medium), then the USBSTOR record by serial
    vol = "volume:1A2B-3C4D"
    assert vol in ids and "device:aa0012345" in ids
    E = _edges(res)
    assert E[(vol, "device:aa0012345")]["rule"] == "volume_label"
    assert E[(vol, "device:aa0012345")]["confidence"] == "medium"
    assert ("device:aa0012345", f"artifact:{env['usbrec']}") in E
    # files with that name + size, medium only -> not expanded further
    assert E[(f"item:{env['file']}", f"artifact:{env['lnk_e']}")]["rule"] == "name_size"
    assert "USB device" in res["story_text"]


def test_amcache_sha1(env):
    case = env["case"]
    CP.build_index(case)
    res = CP.compute_item(case, env["exe"])
    e = _edges(res)[(f"item:{env['exe']}", f"artifact:{env['amcache']}")]
    assert e["kind"] == "inventoried" and e["confidence"] == "high"
    assert e["rule"] in ("sha1", "full_path")


def test_identifier(env):
    res = CP.compute_identifier(env["case"].db, "+91 98000 00001")
    ids = {n["id"] for n in res["nodes"]}
    assert f"entity:{env['entity']}" in ids and f"item:{env['mail']}" in ids
    assert any(e["rule"] == "comms_party" for e in res["edges"])
    res2 = CP.compute_identifier(env["case"].db, "09800000001")
    assert any(e["rule"] == "phone_last10" and e["confidence"] == "medium" for e in res2["edges"])


def test_api_and_report(env):
    case = env["case"]
    ws = os.path.dirname(case.path)
    cid = case.id
    with TestClient(create_app(ws)) as cl:
        r = cl.get(f"/api/cases/{cid}/connections/item/{env['file']}")
        assert r.status_code == 200 and r.json()["root"] == f"item:{env['file']}"
        assert cl.get(f"/api/cases/{cid}/connections/item/999999").status_code == 404
        assert cl.get(f"/api/cases/{cid}/connections/item/{env['file']}?depth=3").status_code == 400
        assert cl.get(f"/api/cases/{cid}/connections/artifact/{env['lnk_e']}").status_code == 200
        assert cl.get(f"/api/cases/{cid}/connections/identifier", params={"value": "ravi@example.test"}).status_code == 200
        st = cl.get(f"/api/cases/{cid}/provenance/status").json()
        assert st["built"] is False and "full_path" in st["rules"]
        r = cl.post(f"/api/cases/{cid}/provenance/rebuild?wait=1")
        assert r.status_code == 200 and r.json()["result"]["keys"] > 0
        assert cl.get(f"/api/cases/{cid}/provenance/status").json()["built"]
        # the legacy graph endpoint is untouched
        assert cl.get(f"/api/cases/{cid}/connections", params={"item_id": env["file"]}).status_code == 200
    # report annex
    from analyser.features.report_render.model import build_model, normalise_settings
    s = normalise_settings({"include": {"connections": [env["file"]], "findings": False}})
    m = build_model(case, s, 1, time.time(), "tester")
    sec = [x for x in m["sections"] if x["anchor"] == "sec-connections"]
    assert sec and any(b.get("t") == "table" and b["rows"] for b in sec[0]["blocks"])
    audit = [r[0] for r in case.db.execute("SELECT action FROM audit")]
    assert "provenance.index" in audit
