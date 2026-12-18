"""Threat / IOC analysis (analyser/features/threat*.py, docs/validation/threat.md).

Synthetic data only: harmless marker strings instead of malware, random bytes for entropy, a hand-built minimal PE
header, the public python-evtx / plaso Security.evtx test log (tests/fixtures/windows/SOURCES.md) for Sigma."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import lzma
import os
import random
import re
import sqlite3
import struct
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.features import threat as TH
from analyser.features import threat_entropy as TE
from analyser.features import threat_ioc as TI
from analyser.features import threat_sigma as TS
from analyser.features import threat_yara as TY

HDR = {"X-Examiner": "Examiner One"}
FIX = Path(__file__).parent / "fixtures" / "windows"
MARKER = b"CASE-ANALYSER-THREAT-TEST-MARKER-0001"     # harmless test string (EICAR-like, not malware)
YARA_RULE = """
rule CA_Test_Marker : test demo {
  meta:
    description = "Harmless test marker used by the test-suite"
    severity = "high"
  strings:
    $m = "CASE-ANALYSER-THREAT-TEST-MARKER"
    $h = { 43 41 53 45 2D }
  condition:
    $m and $h
}
"""
SIGMA_LOGON = """
title: Interactive logon (test rule)
id: 7f1b0d0e-0000-4000-8000-000000000001
status: test
level: medium
tags: [attack.initial_access, attack.t1078]
logsource: {product: windows, service: security}
detection:
  sel:
    EventID: 4624
    LogonType: 2
  condition: sel
"""
SIGMA_SYSMON = """
title: Whoami via process creation (test rule)
level: high
logsource: {product: windows, category: process_creation}
detection:
  sel: {Image|endswith: '\\whoami.exe'}
  condition: sel
"""


def evtx_bytes(name: str) -> bytes:
    p = FIX / name
    return p.read_bytes() if p.exists() else lzma.decompress((FIX / (name + ".xz")).read_bytes())


def tiny_pe(signed: bool = True) -> bytes:
    rnd = random.Random(7)
    raw = bytes(rnd.getrandbits(8) for _ in range(8192))
    dos = bytearray(64)
    dos[0:2] = b"MZ"
    struct.pack_into("<I", dos, 0x3C, 64)
    coff = struct.pack("<HHIIIHH", 0x8664, 1, 1700000000, 0, 0, 240, 0x0022)
    opt = bytearray(240)
    struct.pack_into("<H", opt, 0, 0x20B)
    struct.pack_into("<H", opt, 68, 3)
    struct.pack_into("<I", opt, 108, 16)
    if signed:
        struct.pack_into("<II", opt, 112 + 8 * 4, 0x400 + len(raw), 16)
    sec = struct.pack("<8sIIIIIIHHI", b".text", len(raw), 0x1000, len(raw), 0x400, 0, 0, 0, 0, 0x60000020)
    head = bytes(dos) + b"PE\x00\x00" + coff + bytes(opt) + sec
    return head + b"\x00" * (0x400 - len(head)) + raw + (b"\x30" * 16 if signed else b"")


# ================================================================================================ unit: Sigma
def _rule(text: str) -> TS.Rule:
    rules, problems = TS.load_rules({"r.yml": text})
    assert not problems, problems
    return rules[0]


def ev(**kw):
    return TS.prepare(kw, {})


def test_sigma_modifiers_and_conditions():
    r = _rule("""
title: t
logsource: {product: windows}
detection:
  a: {CommandLine|contains|all: ['-enc', 'hidden']}
  b: {Image|endswith: ['\\powershell.exe', '\\pwsh.exe']}
  c: {User|startswith: 'NT AUTHORITY'}
  d: {CommandLine|re: '^C:\\\\Temp\\\\[a-z]+\\.exe'}
  condition: (a and b) and not c or d
""")
    assert r.match(ev(CommandLine="powershell -ENC abc -w HIDDEN", Image="C:\\x\\PowerShell.exe", User="bob"))
    assert not r.match(ev(CommandLine="powershell -enc abc", Image="C:\\x\\powershell.exe", User="bob"))  # all
    assert not r.match(ev(CommandLine="-enc hidden", Image="C:\\x\\powershell.exe", User="NT AUTHORITY\\SYSTEM"))
    assert r.match(ev(CommandLine="C:\\Temp\\evil.exe"))                        # re (case-sensitive)
    assert not r.match(ev(CommandLine="c:\\temp\\evil.exe"))


def test_sigma_wildcards_null_numbers_keywords_of():
    r = _rule("""
title: t
logsource: {product: windows, service: security}
detection:
  sel1: {TargetUserName: 'adm*n?'}
  sel2: {EventID: [4625, 4771], SubStatus: null}
  kw: ['mimikatz', 'sekurlsa']
  condition: 1 of sel* or all of kw
""")
    assert r.applies("Security", 4625) == {} and r.applies("System", 4625) is None
    assert r.match(ev(TargetUserName="ADMIN1"))
    assert not r.match(ev(TargetUserName="admin12"))
    assert r.match(ev(EventID=4625))                          # null = field absent
    assert not r.match(ev(EventID=4625, SubStatus="0xc000006a"))
    assert r.match(ev(EventID="4771"))
    assert r.match(ev(x="sekurlsa::logonpasswords from mimikatz"))   # all of kw: single keyword list -> any value


def test_sigma_base64offset_windash_cidr_exists_and_category_alias():
    r = _rule("""
title: t
logsource: {product: windows}
detection:
  b64: {CommandLine|base64offset|contains: 'http://'}
  wd: {CommandLine|windash|contains: ' -exec bypass'}
  net: {DestinationIp|cidr: '10.0.0.0/8'}
  ex: {ParentCommandLine|exists: true}
  condition: b64 or wd or net or ex
""")
    for pre in ("", "a", "ab"):
        enc = base64.b64encode((pre + "x http://evil").encode()).decode()
        assert r.match(ev(CommandLine=f"powershell -enc {enc}")), pre
    assert r.match(ev(CommandLine="powershell /exec bypass"))
    assert r.match(ev(DestinationIp="10.1.2.3")) and not r.match(ev(DestinationIp="11.1.2.3"))
    assert r.match(ev(ParentCommandLine="x")) and not r.match(ev(Other="y"))
    pc = _rule(SIGMA_SYSMON)
    al = pc.applies("Security", 4688)
    assert al and al["Image"] == "NewProcessName"
    assert pc.match(TS.prepare({"NewProcessName": "C:\\Windows\\System32\\whoami.exe"}, al))
    assert pc.applies("Microsoft-Windows-Sysmon/Operational", 1) == {}
    assert pc.applies("Microsoft-Windows-Sysmon/Operational", 3) is None


def test_sigma_unsupported_is_reported_not_evaluated():
    files = {
        "agg.yml": "title: a\nlogsource: {product: windows}\ndetection:\n  s: {EventID: 1}\n  condition: s | count() > 5\n",
        "linux.yml": "title: l\nlogsource: {product: linux}\ndetection:\n  s: {x: 1}\n  condition: s\n",
        "mod.yml": "title: m\nlogsource: {product: windows}\ndetection:\n  s: {x|expand: '%a%'}\n  condition: s\n",
        "multi.yml": "title: a\n---\ntitle: b\n",
        "bad.yml": "title: [unclosed\n",
        "ok.yml": SIGMA_LOGON,
    }
    rules, problems = TS.load_rules(files)
    assert [r.title for r in rules] == ["Interactive logon (test rule)"]
    errs = {p["file"]: p["error"] for p in problems}
    assert set(errs) == {"agg.yml", "linux.yml", "mod.yml", "multi.yml", "bad.yml"}
    assert "aggregation" in errs["agg.yml"] and "not Windows" in errs["linux.yml"] and "expand" in errs["mod.yml"]
    assert rules[0].attack == ["T1078"] and rules[0].level == "medium"


def test_sigma_event_fields_from_xml():
    xml = ('<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event"><System>'
           '<Provider Name="Microsoft-Windows-Sysmon"/><EventID>1</EventID><Channel>Microsoft-Windows-Sysmon/'
           'Operational</Channel><Computer>PC1</Computer></System><EventData><Data Name="Image">C:\\a\\whoami.exe'
           '</Data><Data Name="CommandLine">whoami /all</Data><Data>unnamed1</Data></EventData></Event>')
    e = TS.event_fields(xml)
    assert e["EventID"] == 1 and e["Image"] == "C:\\a\\whoami.exe" and e["Data"] == "unnamed1"
    r = _rule(SIGMA_SYSMON)
    assert r.match(TS.prepare(e, r.applies(e["Channel"], e["EventID"])))


# ================================================================================================ unit: IOC
def test_ioc_parsing_text_csv_stix():
    rows, bad, info = TI.parse_any("# comment\nhxxps://login[.]evil-example[.]net/a\n203.0.113.66\n"
                                   "BAD-DOMAIN.example.\nx@evil-example.net\n2001:db8::1\nnot an indicator\n")
    assert info["format"] == "text" and len(rows) == 5 and len(bad) == 1
    norm = {(r["type"], TI.normalise(r["type"], r["value"])) for r in rows}
    assert ("url", "https://login.evil-example.net/a") in norm and ("domain", "bad-domain.example") in norm
    assert ("ipv6", "2001:db8::1") in norm
    rows, bad, info = TI.parse_any("type,value,description\nsha256," + "A" * 64 + ",dropper\nip,198.51.100.9,c2\n"
                                   "md5,zz,broken\n")
    assert info["format"] == "csv" and [r["type"] for r in rows] == ["sha256", "ipv4", "md5"]
    with pytest.raises(ValueError):
        TI.normalise("md5", "zz")
    bundle = {"type": "bundle", "id": "bundle--1", "objects": [
        {"type": "indicator", "id": "indicator--1", "name": "C2", "pattern_type": "stix",
         "pattern": "[ipv4-addr:value = '198.51.100.7'] OR [domain-name:value = 'c2.example']"},
        {"type": "indicator", "id": "indicator--2", "pattern_type": "stix",
         "pattern": "[file:hashes.'SHA-256' = '" + "b" * 64 + "' AND file:hashes.MD5 = '" + "c" * 32 + "']"},
        {"type": "indicator", "id": "indicator--3", "pattern_type": "stix",
         "pattern": "[url:value LIKE '%evil%']"},
        {"type": "indicator", "id": "indicator--4", "pattern_type": "snort", "pattern": "alert ..."},
        {"type": "indicator", "id": "indicator--5", "pattern_type": "stix",
         "pattern": "[ipv4-addr:value = '1.2.3.4' AND domain-name:value = 'a.example']"},
        {"type": "email-addr", "id": "email-addr--1", "value": "boss@evil-example.net"},
        {"type": "malware", "id": "malware--1", "name": "x"}]}
    rows, bad, info = TI.parse_any(json.dumps(bundle))
    assert info["format"] == "stix" and info["skipped_patterns"] == 3
    assert {(r["type"], r["value"]) for r in rows} == {("ipv4", "198.51.100.7"), ("domain", "c2.example"),
                                                       ("sha256", "b" * 64), ("md5", "c" * 32),
                                                       ("email", "boss@evil-example.net")}


# ================================================================================================ unit: entropy / PE
def test_entropy_and_pe_facts():
    assert TE.entropy(b"") == 0.0 and TE.entropy(b"a" * 5000) == 0.0
    assert TE.entropy(bytes(range(256)) * 64) == pytest.approx(8.0)
    assert TE.known_compressed("application/zip", "zip", b"PK\x03\x04") and TE.known_compressed(None, "", b"%PDF-1.7")
    assert TE.known_compressed("application/octet-stream", "bin", os.urandom(16).replace(b"PK", b"xx")) is None
    pe = TE.pe_facts(tiny_pe())
    assert pe["machine"] == "x64" and pe["compile_time"] == 1700000000 and pe["subsystem"] == "Windows console"
    assert pe["signature_present"] is True and pe["dll"] is False and pe["packed_hint"] is True
    assert pe["sections"][0]["name"] == ".text" and pe["sections"][0]["entropy"] > 7.9
    assert TE.pe_facts(tiny_pe(signed=False))["signature_present"] is False
    assert TE.pe_facts(b"MZ" + b"\x00" * 100) is None
    assert TE.sampled_ranges(10) == [(0, 10)] and len(TE.sampled_ranges(10 ** 9, 10 ** 6)) == TE.SAMPLES


# ================================================================================================ unit: YARA
yara_needed = pytest.mark.skipif(not TY.available(), reason="yara-python not installed")


@yara_needed
def test_yara_compile_and_scan_bounded():
    rules, names, errors, _ = TY.compile_files({"good.yar": YARA_RULE, "broken.yar": "rule x { condition: }",
                                                "inc.yar": 'include "other.yar"\nrule y { condition: true }'})
    assert names == ["good:CA_Test_Marker"]
    assert {e["file"] for e in errors} == {"broken.yar", "inc.yar"}
    data = b"x" * 10 + MARKER + b"y" * 5 + MARKER * 30
    m = TY.scan(rules, data)
    assert len(m) == 1 and m[0]["rule"] == "CA_Test_Marker" and m[0]["tags"] == ["test", "demo"]
    assert m[0]["meta"]["severity"] == "high"
    assert m[0]["strings"][0]["offset"] == 10 and m[0]["strings"][0]["text"].startswith("CASE-ANALYSER")
    assert len(m[0]["strings"]) == TY.MAX_STRINGS and m[0]["strings_truncated"] and m[0]["string_matches"] == 62
    assert TY.scan(rules, b"clean") == []


# ================================================================================================ end to end
def _add_item(case, iid, name, data: bytes, category="Other", ext=None, mime=None, meta=None):
    sha = case.cas.put_bytes(data)
    case.db.execute("INSERT INTO items(id, evidence_id, parent_id, vpath, name, ext, size, mime, category, mtime, "
                    "md5, sha1, sha256, stored, meta) VALUES (?,1,1,?,?,?,?,?,?,?,?,?,?,1,?)",
                    (iid, f"ev1:/{name}", name, ext if ext is not None else name.rsplit(".", 1)[-1].lower(),
                     len(data), mime, category, 1700000000 + iid, hashlib.md5(data).hexdigest(),
                     hashlib.sha1(data).hexdigest(), sha, json.dumps(meta) if meta else None))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "appdata"))
    monkeypatch.delenv("CASE_ANALYSER_EDITION", raising=False)
    ws = tmp_path / "ws"
    case = Case.create(str(ws), "Operation Threat", "", "QA")
    db = case.db
    db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1, 'PC', '/src', 0, 'done')")
    db.execute("INSERT INTO items(id, evidence_id, vpath, name, ext, is_dir, category) "
               "VALUES (1, 1, 'ev1:/', 'PC', '', 1, 'Folder')")
    rnd = random.Random(42)
    _add_item(case, 2, "dropper.txt", b"hello " + MARKER + b" bye", "Text", mime="text/plain")
    _add_item(case, 3, "copy-of-dropper.txt", b"hello " + MARKER + b" bye", "Text", mime="text/plain")
    _add_item(case, 4, "container.bin", bytes(rnd.getrandbits(8) for _ in range(65536)), "Other",
              mime="application/octet-stream")
    _add_item(case, 5, "archive.zip", b"PK\x03\x04" + bytes(rnd.getrandbits(8) for _ in range(65536)), "Archive",
              mime="application/zip")
    _add_item(case, 6, "tool.exe", tiny_pe(), "Executable", mime="application/x-dosexec")
    _add_item(case, 7, "Security.evtx", evtx_bytes("Security.evtx"), "System", ext="evtx",
              meta={"windows_artifact": "evtx"})
    _add_item(case, 8, "notes.txt", b"call home to c2.bad-domain.example tonight", "Text", mime="text/plain")
    db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (8, 'notes.txt', "
               "'call home to c2.bad-domain.example tonight', '')")
    db.execute("INSERT INTO entities(id, type, value, display) VALUES (1, 'ip', '203.0.113.66', '203.0.113.66')")
    db.execute("INSERT INTO entity_hits(entity_id, item_id, count) VALUES (1, 2, 1)")
    db.execute("INSERT INTO artifacts(id, item_id, type, category, ts, title, data) VALUES (1, 8, 'web.visit', 'Web', "
               "1700000000, 'Login', ?)", (json.dumps({"url": "https://login.evil-example.net/a?b=1",
                                                       "title": "Login"}),))
    db.commit()
    out = {"c": case.id, "path": case.path, "ws": str(ws)}
    case.close()
    with TestClient(create_app(str(ws))) as client:
        out["client"] = client
        yield out


def wait_job(client, cid, jid, timeout=120):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/cases/{cid}/jobs/{jid}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def run(env, kind, **body):
    c = env["client"]
    r = c.post(f"/api/cases/{env['c']}/threat/run", json={"kind": kind, **body}, headers=HDR)
    assert r.status_code == 200, r.text
    j = wait_job(c, env["c"], r.json()["job_id"])
    assert j["status"] == "done", j
    return j


def case_rows(path, sql, args=()):
    con = sqlite3.connect(os.path.join(path, "case.db"))
    con.row_factory = sqlite3.Row
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


@yara_needed
def test_yara_end_to_end_versioning_and_autotag(env, tmp_path):
    c = env["client"]
    folder = tmp_path / "rules"
    (folder / "sub").mkdir(parents=True)
    (folder / "marker.yar").write_text(YARA_RULE)
    (folder / "sub" / "never.yara").write_text('rule Never_Matches { strings: $a = "zzzz-not-present-zzzz" '
                                               'condition: $a }')
    (folder / "readme.txt").write_text("not a rule")
    v = c.post("/api/threat/rulesets/validate", json={"kind": "yara", "path": str(folder)}).json()
    assert v["rule_count"] == 2 and not v["problems"] and v["files"] == 2
    rs = c.post("/api/threat/rulesets", json={"kind": "yara", "name": "Test rules", "path": str(folder),
                                              "auto_tag": "YARA hit"}, headers=HDR).json()
    assert rs["current_version"] == 1 and rs["rule_count"] == 2 and len(rs["sha256"]) == 64
    again = c.post(f"/api/threat/rulesets/{rs['uid']}/import", json={"path": str(folder)}, headers=HDR).json()
    assert again["import"]["unchanged"] and again["current_version"] == 1
    j = run(env, "yara")
    res = j["result"]
    assert res["hits"] == 2 and res["stats"]["distinct_contents"] < res["stats"]["items_in_scope"]
    hits = c.get(f"/api/cases/{env['c']}/threat/hits", params={"kind": "yara"}).json()
    assert {h["item_id"] for h in hits["hits"]} == {2, 3}
    h = c.get(f"/api/cases/{env['c']}/threat/hits/{hits['hits'][0]['id']}").json()
    assert h["rule"] == "marker:CA_Test_Marker" and h["severity"] == "high" and h["source_version"] == 1
    assert h["source_sha256"] == rs["sha256"] and h["detail"]["strings"][0]["offset"] == 6
    tagged = case_rows(env["path"], "SELECT it.item_id FROM item_tags it JOIN tags t ON t.id=it.tag_id "
                                    "WHERE t.name='YARA hit' ORDER BY 1")
    assert [r[0] for r in tagged] == [2, 3]
    # new version: the rule changes -> v2; a re-run replaces the hits of that set and records v2
    (folder / "marker.yar").write_text(YARA_RULE.replace("$m and $h", "$m and $h and filesize < 30"))
    v2 = c.post(f"/api/threat/rulesets/{rs['uid']}/import", json={"path": str(folder)}, headers=HDR).json()
    assert v2["current_version"] == 2 and v2["sha256"] != rs["sha256"]
    j = run(env, "yara", scope={"categories": ["Text"]}, auto_tag=False)
    assert j["result"]["hits"] == 0 and j["result"]["sources"][0]["version"] == 2
    assert c.get(f"/api/cases/{env['c']}/threat/hits", params={"kind": "yara"}).json()["total"] == 0
    det = c.get(f"/api/threat/rulesets/{rs['uid']}").json()
    assert [x["version"] for x in det["versions"]] == [2, 1]
    files = c.get(f"/api/threat/rulesets/{rs['uid']}/files", params={"version": 1}).json()
    assert "filesize" not in files["files"]["marker.yar"]
    # disable -> not used by "all enabled"
    c.put(f"/api/threat/rulesets/{rs['uid']}", json={"enabled": False}, headers=HDR)
    r = c.post(f"/api/cases/{env['c']}/threat/run", json={"kind": "yara"}, headers=HDR)
    assert r.status_code == 400
    # size bound: nothing scanned above max_mb
    c.put(f"/api/threat/rulesets/{rs['uid']}", json={"enabled": True, "current_version": 1}, headers=HDR)
    j = run(env, "yara", max_mb=0.00001)
    assert j["result"]["hits"] == 0 and j["result"]["stats"]["skipped_too_large"] == j["result"]["stats"][
        "items_in_scope"]
    acts = [r["action"] for r in case_rows(env["path"], "SELECT action FROM audit WHERE action LIKE 'threat.%'")]
    assert acts.count("threat.run") == 3
    lib = [x["action"] for x in c.get("/api/threat/audit").json()]
    assert "threat.ruleset.create" in lib and lib.count("threat.ruleset.version") == 2


def test_sigma_on_evtx_fixture(env):
    pytest.importorskip("pyevtx")
    c = env["client"]
    rs = c.post("/api/threat/rulesets", json={"kind": "sigma", "name": "Sigma test",
                                              "files": {"logon.yml": SIGMA_LOGON, "sysmon.yml": SIGMA_SYSMON,
                                                        "agg.yml": "title: a\nlogsource: {product: windows}\n"
                                                                   "detection:\n  s: {EventID: 1}\n"
                                                                   "  condition: s | count() > 5\n"}},
                headers=HDR).json()
    assert rs["rule_count"] == 2 and rs["problems"] == 1
    j = run(env, "sigma")
    st = j["result"]["stats"]
    assert st["logs_from_native"] == 1 and st["records"] == 2261
    # independent count: raw XML of the fixture, regex over EventID 4624 + LogonType 2
    from analyser.extract.parsers.windows import evtx as E
    data = evtx_bytes("Security.evtx")
    expected = 0
    for rec in E.iter_records(lambda: io.BytesIO(data)):
        x = rec["_rec"].xml_string
        if rec["event_id"] == 4624 and re.search(r'<Data Name="LogonType">2</Data>', x):
            expected += 1
    assert expected == 84
    assert j["result"]["hits"] == expected
    hits = c.get(f"/api/cases/{env['c']}/threat/hits", params={"kind": "sigma", "page_size": 5}).json()
    h = c.get(f"/api/cases/{env['c']}/threat/hits/{hits['hits'][0]['id']}").json()
    assert h["rule"] == "Interactive logon (test rule)" and h["severity"] == "medium" and h["item_id"] == 7
    assert h["detail"]["fields"]["LogonType"] == "2" and h["detail"]["attack"] == ["T1078"]
    assert h["detail"]["record_id"] and h["ts"]


def test_ioc_lists_end_to_end(env):
    c = env["client"]
    text = ("# test IOCs\n" + hashlib.sha256(b"hello " + MARKER + b" bye").hexdigest() + " # marker file\n"
            "203.0.113.66\nevil-example.net\nbad-domain.example\nhxxp://unused[.]example/x\n")
    lst = c.post("/api/threat/ioc-lists", json={"name": "Case IOCs", "source": "test", "text": text,
                                                "auto_tag": "IOC hit"}, headers=HDR).json()
    assert lst["import"]["added"] == 5 and lst["indicators"] == 5
    again = c.post(f"/api/threat/ioc-lists/{lst['uid']}/import", json={"text": "203.0.113.66\n"}, headers=HDR).json()
    assert again["duplicates"] == 1 and again["added"] == 0
    j = run(env, "ioc")
    hits = c.get(f"/api/cases/{env['c']}/threat/hits", params={"kind": "ioc", "page_size": 100}).json()["hits"]
    got = {(h["rule"], h["where_found"]) for h in hits}
    assert ("203.0.113.66", "entity") in got
    assert ("evil-example.net", "artifact") in got                  # sub-domain in browser history URL
    assert ("bad-domain.example", "text") in got                     # phrase in indexed text
    sha = hashlib.sha256(b"hello " + MARKER + b" bye").hexdigest()
    hh = [h for h in hits if h["rule"] == sha][0]
    assert hh["where_found"] == "item hash" and hh["items"] == 2
    assert not any(h["rule"] == "http://unused.example/x" for h in hits)
    assert j["result"]["hits"] == len(hits)
    sec = c.get(f"/api/cases/{env['c']}/threat/items/3").json()
    assert [x["rule"] for x in sec["hits"]] == [sha]
    tagged = case_rows(env["path"], "SELECT DISTINCT it.item_id FROM item_tags it JOIN tags t ON t.id=it.tag_id "
                                    "WHERE t.name='IOC hit' ORDER BY 1")
    assert {2, 3, 8} <= {r[0] for r in tagged}
    # watch-list integration
    wl = c.post("/api/watchlists", json={"name": "From IOC"}, headers=HDR).json()
    r = c.post(f"/api/threat/ioc-lists/{lst['uid']}/to-watchlist", json={"watchlist_uid": wl["uid"]},
               headers=HDR).json()
    assert r["added"] == 4
    kinds = sorted(e["kind"] for e in c.get(f"/api/watchlists/{wl['uid']}/entries").json())
    assert kinds == ["ip", "keyword", "keyword", "keyword"]
    ind = c.get(f"/api/threat/ioc-lists/{lst['uid']}/indicators").json()
    assert ind["total"] == 5 and len(ind["imports"]) == 2


def test_entropy_scan_and_overview(env):
    c = env["client"]
    j = run(env, "entropy", tag="High entropy")
    st = j["result"]["stats"]
    assert st["known_format_high_entropy"] >= 1 and st["pe_files"] == 1
    hits = c.get(f"/api/cases/{env['c']}/threat/hits", params={"kind": "entropy"}).json()["hits"]
    flagged = sorted((h["item_id"], h["rule_ref"]) for h in hits)
    assert (4, "entropy") in flagged and (6, "pe_packed") in flagged
    assert not any(i == 5 for i, _ in flagged)                       # zip: entropy explained by the format
    sec = c.get(f"/api/cases/{env['c']}/threat/items/6").json()
    assert sec["entropy"]["pe"]["signature_present"] and sec["entropy"]["pe"]["compile_time_iso"].startswith("2023")
    z = c.get(f"/api/cases/{env['c']}/threat/items/5").json()["entropy"]
    assert not z["flagged"] and "explained" in z["reason"]
    ov = c.get(f"/api/cases/{env['c']}/overview").json()
    assert any(i["title"].startswith("Threat scan:") and i["action"]["view"] == "threat" for i in ov["insights"])
    x = c.get(f"/api/cases/{env['c']}/threat/hits.xlsx", headers=HDR)
    assert x.status_code == 200 and x.content[:2] == b"PK"
    assert x.headers["x-content-sha256"] == hashlib.sha256(x.content).hexdigest()
    runs = c.get(f"/api/cases/{env['c']}/threat/runs").json()
    assert runs[0]["kind"] == "entropy" and runs[0]["status"] == "done" and runs[0]["engine"]["entropy"]


def test_determinism_same_input_same_hits(env):
    c = env["client"]
    c.post("/api/threat/ioc-lists", json={"name": "L", "text": "203.0.113.66\nbad-domain.example\n"}, headers=HDR)

    def snap():
        run(env, "ioc")
        run(env, "entropy")
        return [tuple(r) for r in case_rows(env["path"], "SELECT kind, source_uid, rule, where_found, matched, "
                                                         "item_id, items, detail FROM threat_hits ORDER BY kind, "
                                                         "source_uid, rule, where_found, matched, item_id")]
    assert snap() == snap()


def test_finalise_hook_and_reader_edition(env, monkeypatch):
    c = env["client"]
    c.post("/api/threat/ioc-lists", json={"name": "L", "text": "203.0.113.66\n"}, headers=HDR)
    case = Case(env["path"])
    try:
        out = TH.on_ingest_finalise(case, "QA")
        case.db.commit()
    finally:
        case.close()
    assert out["ioc"] >= 1 and "entropy" not in out                 # entropy is off by default
    rows = case_rows(env["path"], "SELECT trigger FROM threat_runs")
    assert [r[0] for r in rows] == ["after_ingest"]
    monkeypatch.setenv("CASE_ANALYSER_EDITION", "reader")
    assert c.post(f"/api/cases/{env['c']}/threat/run", json={"kind": "ioc"}).status_code == 403
    assert c.post("/api/threat/ioc-lists", json={"name": "x"}).status_code == 403
    assert c.get(f"/api/cases/{env['c']}/threat/hits").status_code == 200
    assert c.get("/api/threat/status").status_code == 200


def test_status_and_validation_errors(env):
    c = env["client"]
    s = c.get("/api/threat/status").json()
    assert s["engines"]["sigma"]["available"] and "yara" in s["engines"] and s["settings"]["auto_ioc"] is True
    assert c.post("/api/threat/rulesets", json={"kind": "sigma", "files": {"x.yml": "title: [bad"}}).status_code == 400
    assert c.post("/api/threat/rulesets", json={"kind": "nope", "text": "x"}).status_code == 400
    assert c.post(f"/api/cases/{env['c']}/threat/run", json={"kind": "sigma"}).status_code == 400   # nothing imported
    assert c.put("/api/threat/settings", json={"entropy_threshold": 9}).status_code == 400
    assert c.put("/api/threat/settings", json={"auto_yara": True}).json()["auto_yara"] is True
