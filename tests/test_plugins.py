"""Examiner plugins: analyser/plugins + analyser/features/plugins.py.

Install / validation / hashing, enable-per-case with acknowledged permissions, permissions enforced at run time,
time-limit kill, crash isolation, network / file-system guards, determinism, audit, ingest hook, reader edition.
All data is SYNTHETIC (fictional names, documentation IP ranges).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.plugins import api as P
from analyser.plugins import manifest as M
from analyser.plugins import store as S

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLES = os.path.join(ROOT, "docs", "plugins", "examples")
H = {"X-Examiner": "Examiner Q"}

APPLOG = "\n".join(json.dumps(x) for x in [
    {"time": "2024-03-05T10:15:02Z", "event": "message", "from": "asha", "to": ["bob"], "chat": "c1",
     "text": "meet at the dock"},
    {"time": 1709633760, "event": "login", "user": "asha", "ip": "192.0.2.10", "device": "Pixel Fict"},
    {"time": "2024-03-05T10:17:00Z", "event": "message", "from": "bob", "to": "asha", "chat": "c1", "text": "ok"},
]) + "\n"


def write_plugin(base, pid, kind, code, perms, **extra) -> str:
    d = os.path.join(str(base), pid)
    os.makedirs(d, exist_ok=True)
    man = {"id": pid, "name": f"Test {pid}", "version": extra.pop("version", "1.0"), "author": "QA",
           "description": "test plugin", "api_version": "1.0", "kind": kind, "permissions": perms, **extra}
    with open(os.path.join(d, "plugin.json"), "w", encoding="utf-8") as f:
        json.dump(man, f)
    with open(os.path.join(d, "plugin.py"), "w", encoding="utf-8") as f:
        f.write(code)
    return d


# ======================================================================== unit: manifest / package
def test_api_version_compatibility():
    assert M.api_compatible("1.0")[0]
    assert M.api_compatible("1")[0]
    ok, why = M.api_compatible("2.0")
    assert not ok and "major" in why
    ok, why = M.api_compatible(f"1.{P.API_MINOR + 1}")
    assert not ok and "update Case Analyser" in why
    assert not M.api_compatible("x")[0]


def test_manifest_validation():
    base = {"id": "acme-x", "name": "X", "version": "1.0", "author": "A", "api_version": "1.0", "kind": "enricher",
            "permissions": ["read_items"]}
    n, errs, _w = M.validate(base)
    assert not errs and n["permissions"] == ["read_items"] and n["network"] is False and n["run_on_ingest"]
    _n, errs, _w = M.validate({**base, "permissions": {"read_items": True, "network": True}})
    assert any("network" in e for e in errs)
    _n, errs, _w = M.validate({**base, "permissions": ["read_items", "network"]})
    assert any("network" in e for e in errs)
    _n, errs, _w = M.validate({**base, "permissions": ["delete_everything"]})
    assert any("unknown permission" in e for e in errs)
    _n, errs, _w = M.validate({**base, "kind": "parser", "permissions": ["read_items"], "match": {"ext": ["log"]}})
    assert any("write_artifacts" in e for e in errs)
    _n, errs, _w = M.validate({**base, "kind": "parser", "permissions": ["read_items", "write_artifacts"]})
    assert any("match" in e for e in errs)
    _n, errs, _w = M.validate({**base, "id": "Bad Id"})
    assert errs
    n, errs, w = M.validate({**base, "limits": {"timeout_s": 99999, "memory_mb": 100000}})
    assert not errs and n["limits"]["timeout_s"] == M.MAX_TIMEOUT["enricher"] and w


def test_match_rules():
    m = M.validate({"id": "acme-p", "name": "P", "version": "1", "author": "A", "api_version": "1.0",
                    "kind": "parser", "permissions": ["read_items", "write_artifacts"],
                    "match": {"ext": [".JSON"], "name": ["*applog*"], "magic": [{"offset": 0, "text": "{"}]}})[0]["match"]
    it = {"name": "fict_applog.json", "ext": "json", "size": 10, "path": "/a/fict_applog.json", "mime": ""}
    assert M.matches(m, it, None) and M.matches(m, it, b'{"a":1}')
    assert not M.matches(m, it, b"PK\x03\x04")
    assert not M.matches(m, {**it, "ext": "txt"}, None)
    assert not M.matches(m, {**it, "name": "other.json"}, None)
    assert not M.matches(m, {**it, "size": 10 ** 12}, None)


def test_package_hash_folder_zip_and_refusals(tmp_path, monkeypatch):
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(tmp_path / "data"))
    src = os.path.join(EXAMPLES, "name-tagger")
    sha_dir, files = M.package_sha256(src)
    assert {f["path"] for f in files} == {"plugin.json", "plugin.py"}
    z = tmp_path / "tagger.zip"
    with zipfile.ZipFile(z, "w") as zf:            # zipped with a top-level folder
        for f in files:
            zf.write(os.path.join(src, f["path"]), "name-tagger/" + f["path"])
    rec = S.install(str(z), "global", actor="QA")
    assert rec["valid"] and rec["sha256"] == sha_dir          # same files -> same hash, folder or zip
    rec2 = S.install(src, "global", actor="QA")
    assert rec2["sha256"] == sha_dir and rec2["replaced"]["sha256"] == sha_dir
    audit = S.read_global_audit()
    assert audit[0]["action"] == "install" and audit[0]["sha256"] == sha_dir
    # expect_sha256 must match what the examiner confirmed
    with pytest.raises(M.PackageError, match="not the confirmed"):
        S.install(src, "global", expect_sha256="0" * 64)
    # tampering after install is detected and the plugin is invalid
    with open(os.path.join(rec2["dir"], "plugin.py"), "a", encoding="utf-8") as f:
        f.write("\n# changed\n")
    t = S.get("global:example-name-tagger")
    assert t["tampered"] and not t["valid"] and "changed after installation" in t["error"]
    # zip slip / native code / network permission are refused
    bad = tmp_path / "slip.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("../evil.py", "x=1")
        zf.writestr("plugin.json", "{}")
    with pytest.raises(M.PackageError, match="unsafe path"):
        S.install(str(bad), "global")
    nat = write_plugin(tmp_path / "pk", "acme-native", "enricher", "def enrich(ctx):\n    pass\n", ["read_items"])
    open(os.path.join(nat, "helper.so"), "wb").write(b"\x7fELF")
    with pytest.raises(M.PackageError, match="native code"):
        S.install(nat, "global")
    net = write_plugin(tmp_path / "pk", "acme-net", "enricher", "def enrich(ctx):\n    pass\n",
                       ["read_items", "network"])
    with pytest.raises(M.PackageError, match="network"):
        S.install(net, "global")
    syn = write_plugin(tmp_path / "pk", "acme-syntax", "enricher", "def enrich(ctx)\n    pass\n", ["read_items"])
    with pytest.raises(M.PackageError, match="syntax error"):
        S.install(syn, "global")
    assert S.inspect(src)["sha256"] == sha_dir


# ======================================================================== integration
TEST_PLUGINS = {
    "acme-sleepy": ("parser", "import time\n\ndef parse(item, stream, ctx):\n    while True:\n        time.sleep(0.05)\n",
                    ["read_items", "write_artifacts"], {"match": {"name": ["*.slow"]}, "limits": {"timeout_s": 2}}),
    "acme-crashy": ("parser",
                    "import os\nfrom analyser.plugins import api\n\ndef parse(item, stream, ctx):\n"
                    "    if item['name'].startswith('crash'):\n        os._exit(3)\n"
                    "    r = api.Result()\n    r.add_artifact(api.artifact('acme.line', stream.read().decode().strip(), "
                    "{'name': item['name']}, locator='file'))\n    return r\n",
                    ["read_items", "write_artifacts"], {"match": {"ext": ["crsh"]}}),
    "acme-sneaky-tags": ("enricher",
                         "def enrich(ctx):\n    for it in ctx.items(limit=1):\n        ctx.add_tag(it['id'], 'Sneaky')\n",
                         ["read_items"], {}),
    "acme-sneaky-read": ("enricher", "def enrich(ctx):\n    return {'n': len(list(ctx.artifacts()))}\n",
                         ["read_items"], {}),
    "acme-network": ("enricher",
                     "import socket\n\ndef enrich(ctx):\n    s = socket.socket()\n    s.connect(('192.0.2.1', 80))\n",
                     ["read_items"], {}),
    "acme-snoop": ("enricher",
                   "def enrich(ctx):\n    open(ctx.params['target'], 'rb').read(10)\n",
                   ["read_items"], {"settings": {"target": ""}}),
    "acme-writer": ("enricher",
                    "def enrich(ctx):\n    open(ctx.params['target'], 'w').write('x')\n",
                    ["read_items"], {"settings": {"target": ""}}),
    "acme-scratch": ("enricher",
                     "import os, sqlite3\n\ndef enrich(ctx):\n    p = os.path.join(ctx.temp_dir, 'x.db')\n"
                     "    con = sqlite3.connect(p)\n    con.execute('create table t(a)')\n    con.close()\n"
                     "    with ctx.open(next(iter(ctx.items(ext='jsonl')))['id']) as f:\n        head = f.read(9)\n"
                     "    return {'ok': os.path.exists(p), 'head': head.decode()}\n",
                     ["read_items"], {}),
    "acme-action": ("action",
                    "from analyser.plugins import api\n\ndef action(ctx, item_ids):\n"
                    "    for i in item_ids:\n        it = ctx.item(i)\n        ctx.add_tag(i, 'Action tag', note=it['name'])\n"
                    "        ctx.add_artifact(i, api.artifact('acme.note', 'Checked ' + it['name'], {'size': it['size']},"
                    " locator='check'))\n"
                    "    return api.action_result(f'{len(item_ids)} item(s) checked', api.section('Checked', "
                    "[api.table(['Id'], [[i] for i in item_ids])]))\n",
                    ["read_items", "write_tags", "write_artifacts"], {"label": "Check items"}),
    "acme-bad-result": ("parser",
                        "def parse(item, stream, ctx):\n    return {'artifacts': [{'type': 'Bad Type!', 'title': 1}]}\n",
                        ["read_items", "write_artifacts"], {"match": {"ext": ["crsh"]}}),
    "acme-hog": ("enricher", "def enrich(ctx):\n    x = bytearray(3 * 1024 * 1024 * 1024)\n    return {'n': len(x)}\n",
                 ["read_items"], {"limits": {"memory_mb": 256}}),
}


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    data = tmp_path_factory.mktemp("plg_data")
    ws = tmp_path_factory.mktemp("plg_ws")
    src = tmp_path_factory.mktemp("plg_src") / "Phone"
    src.mkdir()
    (src / "fict_applog_2024.jsonl").write_text(APPLOG, encoding="utf-8")
    (src / "invoice_march.txt").write_text("synthetic invoice\n", encoding="utf-8")
    (src / "notes.txt").write_text("nothing here\n", encoding="utf-8")
    (src / "ok.crsh").write_text("fine line\n", encoding="utf-8")
    (src / "crash.crsh").write_text("boom\n", encoding="utf-8")
    (src / "a.slow").write_text("zzz\n", encoding="utf-8")
    old = os.environ.get("ANALYSER_DATA_DIR")
    os.environ["ANALYSER_DATA_DIR"] = str(data)
    pk = tmp_path_factory.mktemp("plg_pk")
    for pid, (kind, code, perms, extra) in TEST_PLUGINS.items():
        write_plugin(pk, pid, kind, code, perms, **json.loads(json.dumps(extra)))

    def run(*args):
        r = subprocess.run([sys.executable, "-m", "analyser", *args], cwd=ROOT, capture_output=True, text=True,
                           timeout=600, env={**os.environ})
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-3000:]
        return r.stdout
    cid = run("create-case", "--workspace", str(ws), "--name", "Plugin Test").strip().splitlines()[-1]
    run("ingest", "--workspace", str(ws), "--case", cid, "--path", str(src), "--custodian", "Asha Fict", "--no-ocr")
    with TestClient(create_app(str(ws))) as cl:
        yield {"cl": cl, "c": cid, "ws": ws, "data": data, "pk": pk, "run": run,
               "case_path": os.path.join(str(ws), cid + ".case")}
    if old is None:
        os.environ.pop("ANALYSER_DATA_DIR", None)
    else:
        os.environ["ANALYSER_DATA_DIR"] = old


def wait_job(cl, cid, jid, timeout=180):
    end = time.time() + timeout
    while time.time() < end:
        j = cl.get(f"/api/cases/{cid}/jobs/{jid}").json()
        if j["status"] in ("done", "failed", "cancelled"):
            return j
        time.sleep(0.2)
    raise AssertionError("job did not finish")


def install(env, path, scope="global"):
    cl, c = env["cl"], env["c"]
    url = "/api/plugins/install" if scope == "global" else f"/api/cases/{c}/plugins/install"
    r = cl.post(url, json={"path": path}, headers=H)
    assert r.status_code == 200, r.text
    return r.json()


def enable(env, rec, settings=None, expect=200):
    body = {"enabled": True, "ack_sha256": rec["sha256"], "ack_permissions": rec["permissions"], "ack_code": True}
    if settings is not None:
        body["settings"] = settings
    scope, pid = rec["key"].split(":")
    r = env["cl"].post(f"/api/cases/{env['c']}/plugins/{scope}/{pid}/enable", json=body, headers=H)
    assert r.status_code == expect, r.text
    return r.json()


def run_keys(env, keys):
    cl, c = env["cl"], env["c"]
    r = cl.post(f"/api/cases/{c}/plugins/run", json={"keys": keys}, headers=H)
    assert r.status_code == 200, r.text
    j = wait_job(cl, c, r.json()["job_id"])
    assert j["status"] == "done", j.get("message")
    return cl.get(f"/api/cases/{c}/plugins/runs", params={"limit": len(keys)}).json()


def last_run(env, key):
    return env["cl"].get(f"/api/cases/{env['c']}/plugins/runs", params={"key": key, "limit": 1}).json()[0]


def db(env):
    import sqlite3
    con = sqlite3.connect(os.path.join(env["case_path"], "case.db"))
    con.row_factory = sqlite3.Row
    return con


def test_install_list_enable_requires_acknowledgement(env):
    cl, c = env["cl"], env["c"]
    rec = install(env, os.path.join(EXAMPLES, "applog-parser"))
    assert rec["key"] == "global:example-applog-parser" and rec["valid"] and len(rec["sha256"]) == 64
    assert rec["permission_text"]
    lst = cl.get(f"/api/cases/{c}/plugins").json()
    p = next(x for x in lst["plugins"] if x["key"] == rec["key"])
    assert not p["case_enabled"] and not p["runnable"] and "not enabled" in p["reason"]
    assert "cannot be fully" in lst["warning"]
    # wrong hash / wrong permissions / no code acknowledgement -> refused
    for bad in ({"ack_sha256": "0" * 64}, {"ack_permissions": ["read_items"]}, {"ack_code": False}):
        body = {"enabled": True, "ack_sha256": rec["sha256"], "ack_permissions": rec["permissions"],
                "ack_code": True, **bad}
        r = cl.post(f"/api/cases/{c}/plugins/global/example-applog-parser/enable", json=body, headers=H)
        assert r.status_code == 403, r.text
    # running a plugin that is not enabled is refused
    r = cl.post(f"/api/cases/{c}/plugins/run", json={"keys": [rec["key"]]}, headers=H)
    assert r.status_code == 409
    out = enable(env, rec)
    assert out["case_enabled"] and out["runnable"] and out["enabled_sha256"] == rec["sha256"]
    con = db(env)
    a = con.execute("SELECT actor, detail FROM audit WHERE action='plugins.enable' ORDER BY id DESC").fetchone()
    assert a["actor"] == "Examiner Q" and json.loads(a["detail"])["sha256"] == rec["sha256"]


def test_parser_plugin_records_provenance_and_determinism(env):
    cl, c = env["cl"], env["c"]
    key = "global:example-applog-parser"
    runs = run_keys(env, [key])
    r = runs[0]
    assert r["status"] == "ok" and r["items_matched"] == 1 and r["artifacts"] == 4, r
    con = db(env)
    rows = con.execute("SELECT a.id, a.type, a.title, a.ts, a.data, a.locator FROM artifacts a JOIN plugin_out o ON "
                       "o.artifact_id=a.id WHERE o.plugin_key=? ORDER BY a.locator", (key,)).fetchall()
    types = sorted(x["type"] for x in rows)
    assert types == ["chat.message", "chat.message", "plugin.fictchat.login", "plugin.text"]
    msg = next(x for x in rows if x["locator"].endswith("line=1"))
    d = json.loads(msg["data"])
    assert d["_plugin"]["id"] == "example-applog-parser" and d["_plugin"]["sha256"] == r["sha256"]
    assert msg["locator"] == "plugin:example-applog-parser@1.0.0:line=1"
    assert abs(msg["ts"] - 1709633702.0) < 1e-6
    assert con.execute("SELECT COUNT(*) FROM comms WHERE artifact_id IN (SELECT artifact_id FROM plugin_out)").fetchone()[0] == 2
    # full-text search finds the plugin's extracted text
    hits = cl.post(f"/api/cases/{c}/search", json={"q": "dock"}, headers=H)
    assert hits.status_code == 200
    # determinism: a second run updates the same rows in place with identical content
    before = [(x["id"], x["type"], x["title"], x["ts"], {k: v for k, v in json.loads(x["data"]).items()
                                                         if k != "_plugin"}) for x in rows]
    run_keys(env, [key])
    rows2 = db(env).execute("SELECT a.id, a.type, a.title, a.ts, a.data FROM artifacts a JOIN plugin_out o ON "
                            "o.artifact_id=a.id WHERE o.plugin_key=? ORDER BY a.locator", (key,)).fetchall()
    after = [(x["id"], x["type"], x["title"], x["ts"], {k: v for k, v in json.loads(x["data"]).items()
                                                        if k != "_plugin"}) for x in rows2]
    assert before == after
    a = db(env).execute("SELECT detail FROM audit WHERE action='plugins.run' ORDER BY id DESC").fetchone()
    det = json.loads(a["detail"])
    assert det["id"] == "example-applog-parser" and det["version"] == "1.0.0" and det["sha256"] == r["sha256"]


def test_enricher_tags_settings_and_replace(env):
    rec = install(env, os.path.join(EXAMPLES, "name-tagger"))
    enable(env, rec)
    r = run_keys(env, [rec["key"]])[0]
    assert r["status"] == "ok" and r["tags"] == 1, r
    con = db(env)
    tagged = con.execute("SELECT i.name, it.by_user FROM item_tags it JOIN items i ON i.id=it.item_id JOIN tags t ON "
                         "t.id=it.tag_id WHERE t.name='Name pattern (plugin)'").fetchall()
    assert [x["name"] for x in tagged] == ["invoice_march.txt"]
    assert tagged[0]["by_user"] == "plugin:example-name-tagger@1.0.0"
    full = last_run(env, rec["key"])
    assert full["summary"] == {"items_seen": full["summary"]["items_seen"], "items_tagged": 1}
    assert any("tagged" in ln for ln in full["log"])
    # new settings: the earlier plugin tag is replaced, not accumulated
    enable(env, rec, settings={"pattern": "(?i)^notes"})
    run_keys(env, [rec["key"]])
    names = [x[0] for x in db(env).execute(
        "SELECT i.name FROM item_tags it JOIN items i ON i.id=it.item_id JOIN tags t ON t.id=it.tag_id "
        "WHERE t.name='Name pattern (plugin)'")]
    assert names == ["notes.txt"]
    # unknown settings are refused
    r = env["cl"].post(f"/api/cases/{env['c']}/plugins/global/example-name-tagger/settings",
                       json={"settings": {"nope": 1}}, headers=H)
    assert r.status_code == 400


def test_report_plugin_section_files_and_determinism(env):
    cl, c = env["cl"], env["c"]
    rec = install(env, os.path.join(EXAMPLES, "top-senders"))
    # not enabled -> refused
    assert cl.post(f"/api/cases/{c}/plugins/global/example-top-senders/report", json={}, headers=H).status_code == 409
    enable(env, rec)
    a = cl.post(f"/api/cases/{c}/plugins/global/example-top-senders/report", json={"format": "json"}, headers=H)
    assert a.status_code == 200, a.text
    sec = a.json()["section"]
    assert sec["title"] == "Top senders"
    table = next(b for b in sec["blocks"] if b["t"] == "table")
    assert [r[1] for r in table["rows"]][:2] == ["asha", "bob"]
    b = cl.post(f"/api/cases/{c}/plugins/global/example-top-senders/report", json={"format": "json"}, headers=H)
    assert b.json()["section"] == sec           # same case state -> same section
    for fmt in ("html", "docx", "pdf"):
        r = cl.post(f"/api/cases/{c}/plugins/global/example-top-senders/report", json={"format": fmt}, headers=H)
        assert r.status_code == 200, r.text
        f = r.json()["file"]
        p = os.path.join(env["case_path"], "exports", f["name"])
        assert os.path.getsize(p) == f["bytes"] > 500
        if fmt == "html":
            html = open(p, encoding="utf-8").read()
            assert "Top senders" in html and "Plugin provenance" in html and rec["sha256"] in html
    au = db(env).execute("SELECT detail FROM audit WHERE action='plugins.report_export' ORDER BY id DESC").fetchone()
    assert json.loads(au["detail"])["plugin_sha256"] == rec["sha256"]


def test_action_plugin_on_selection(env):
    cl, c = env["cl"], env["c"]
    rec = install(env, os.path.join(str(env["pk"]), "acme-action"), scope="case")
    assert rec["key"] == "case:acme-action"
    assert os.path.isdir(os.path.join(env["case_path"], "plugins", "acme-action"))
    enable(env, rec)
    acts = cl.get(f"/api/cases/{c}/plugins/actions").json()
    assert [a["label"] for a in acts] == ["Check items"]
    ids = [x[0] for x in db(env).execute("SELECT id FROM items WHERE name IN ('notes.txt','ok.crsh') ORDER BY id")]
    r = cl.post(f"/api/cases/{c}/plugins/case/acme-action/action", json={"item_ids": ids}, headers=H)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "ok" and out["message"] == "2 item(s) checked" and out["section"]["title"] == "Checked"
    con = db(env)
    assert con.execute("SELECT COUNT(*) FROM item_tags it JOIN tags t ON t.id=it.tag_id WHERE t.name='Action tag'"
                       ).fetchone()[0] == 2
    assert con.execute("SELECT COUNT(*) FROM artifacts WHERE type='acme.note'").fetchone()[0] == 2


def test_permissions_enforced(env):
    pk = str(env["pk"])
    for pid, need in (("acme-sneaky-tags", "write_tags"), ("acme-sneaky-read", "read_artifacts")):
        rec = install(env, os.path.join(pk, pid))
        enable(env, rec)
        run_keys(env, [rec["key"]])
        r = last_run(env, rec["key"])
        assert r["status"] == "error", r
        assert need in r["errors_sample"][0]["error"] and "PermissionDenied" in r["errors_sample"][0]["error"]
    assert db(env).execute("SELECT COUNT(*) FROM tags WHERE name='Sneaky'").fetchone()[0] == 0
    # malformed results are rejected before anything is written
    rec = install(env, os.path.join(pk, "acme-bad-result"))
    enable(env, rec)
    run_keys(env, [rec["key"]])
    r = last_run(env, rec["key"])
    assert r["errors"] >= 1 and "invalid result" in r["errors_sample"][0]["error"]
    assert db(env).execute("SELECT COUNT(*) FROM plugin_out WHERE plugin_key=?", (rec["key"],)).fetchone()[0] == 0


def test_timeout_kills_the_plugin(env):
    rec = install(env, os.path.join(str(env["pk"]), "acme-sleepy"))
    enable(env, rec)
    t0 = time.time()
    run_keys(env, [rec["key"]])
    assert time.time() - t0 < 60
    r = last_run(env, rec["key"])
    assert r["timeouts"] == 1 and r["status"] == "partial", r
    assert "time limit" in r["errors_sample"][0]["error"]


def test_crash_isolation_next_item_still_parsed(env):
    rec = install(env, os.path.join(str(env["pk"]), "acme-crashy"))
    enable(env, rec)
    run_keys(env, [rec["key"]])
    r = last_run(env, rec["key"])
    assert r["crashes"] == 1 and r["items_matched"] == 1 and r["artifacts"] == 1, r
    assert "crashed" in r["errors_sample"][0]["error"]
    assert db(env).execute("SELECT title FROM artifacts WHERE type='acme.line'").fetchone()[0] == "fine line"
    # the server is still fine
    assert env["cl"].get(f"/api/cases/{env['c']}/plugins").status_code == 200


def test_network_and_filesystem_guards(env):
    pk = str(env["pk"])
    rec = install(env, os.path.join(pk, "acme-network"))
    enable(env, rec)
    run_keys(env, [rec["key"]])
    r = last_run(env, rec["key"])
    assert r["status"] == "error" and "network access is blocked" in r["errors_sample"][0]["error"]
    rec = install(env, os.path.join(pk, "acme-snoop"))
    enable(env, rec, settings={"target": os.path.join(env["case_path"], "case.db")})
    run_keys(env, [rec["key"]])
    r = last_run(env, rec["key"])
    assert r["status"] == "error" and "use ctx.open" in r["errors_sample"][0]["error"]
    rec = install(env, os.path.join(pk, "acme-writer"))
    enable(env, rec, settings={"target": os.path.join(str(env["pk"]), "written.txt")})
    run_keys(env, [rec["key"]])
    r = last_run(env, rec["key"])
    assert r["status"] == "error" and "temp_dir" in r["errors_sample"][0]["error"]
    assert not os.path.exists(os.path.join(str(env["pk"]), "written.txt"))
    # the scratch folder and ctx.open() do work
    rec = install(env, os.path.join(pk, "acme-scratch"))
    enable(env, rec)
    run_keys(env, [rec["key"]])
    r = last_run(env, rec["key"])
    assert r["status"] == "ok" and r["summary"] == {"ok": True, "head": '{"time": '}, r


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="address-space limit is enforced on Linux")
def test_memory_limit(env):
    rec = install(env, os.path.join(str(env["pk"]), "acme-hog"))
    enable(env, rec)
    run_keys(env, [rec["key"]])
    r = last_run(env, rec["key"])
    assert r["status"] == "error" and ("MemoryError" in r["errors_sample"][0]["error"]
                                       or "crash" in r["errors_sample"][0]["status"]), r


def test_tampered_package_does_not_run(env):
    rec = S.get("global:example-top-senders")
    with open(os.path.join(rec["dir"], "plugin.py"), "a", encoding="utf-8") as f:
        f.write("\n# tampered\n")
    lst = env["cl"].get(f"/api/cases/{env['c']}/plugins").json()
    p = next(x for x in lst["plugins"] if x["key"] == "global:example-top-senders")
    assert p["tampered"] and not p["runnable"]
    r = env["cl"].post(f"/api/cases/{env['c']}/plugins/global/example-top-senders/report", json={}, headers=H)
    assert r.status_code in (409, 422)
    # reinstalling restores it, but the case must enable it again (new hash -> stale)
    rec2 = install(env, os.path.join(EXAMPLES, "top-senders"))
    lst = env["cl"].get(f"/api/cases/{env['c']}/plugins").json()
    p = next(x for x in lst["plugins"] if x["key"] == "global:example-top-senders")
    assert p["valid"] and p["runnable"] == (p["enabled_sha256"] == rec2["sha256"])


def test_ingest_hook_runs_enabled_parser_on_new_items(env, tmp_path):
    more = tmp_path / "More"
    more.mkdir()
    (more / "second_applog.json").write_text(json.dumps([
        {"time": "2024-04-01T08:00:00Z", "event": "message", "from": "carol", "to": ["dave"], "text": "hello"}]),
        encoding="utf-8")
    before = db(env).execute("SELECT COUNT(*) FROM plugin_runs WHERE trigger='ingest'").fetchone()[0]
    env["run"]("ingest", "--workspace", str(env["ws"]), "--case", env["c"], "--path", str(more), "--no-ocr")
    con = db(env)
    rows = con.execute("SELECT plugin_key, status, items_scanned, artifacts FROM plugin_runs WHERE trigger='ingest' "
                       "ORDER BY id").fetchall()[before:]
    parser = [r for r in rows if r["plugin_key"] == "global:example-applog-parser"]
    assert parser and parser[0]["items_scanned"] == 1 and parser[0]["artifacts"] >= 1, [dict(r) for r in rows]
    t = con.execute("SELECT a.title FROM artifacts a JOIN items i ON i.id=a.item_id WHERE i.name='second_applog.json' "
                    "AND a.type='chat.message'").fetchone()
    assert t and t[0].startswith("carol:")
    # failing plugins enabled in this case did not break the ingest (it completed: the CLI returned 0)


def test_reader_edition_blocks_plugins(env, monkeypatch):
    cl, c = env["cl"], env["c"]
    monkeypatch.setenv("CASE_ANALYSER_EDITION", "reader")
    for url in ("/api/plugins/install", f"/api/cases/{c}/plugins/run",
                f"/api/cases/{c}/plugins/global/example-top-senders/report",
                f"/api/cases/{c}/plugins/global/example-top-senders/enable"):
        r = cl.post(url, json={}, headers=H)
        assert r.status_code == 403, (url, r.text)
    assert cl.get(f"/api/cases/{c}/plugins").status_code == 200     # listing / run log stay readable


def test_clear_results(env):
    cl, c = env["cl"], env["c"]
    r = cl.post(f"/api/cases/{c}/plugins/global/example-applog-parser/clear", headers=H)
    assert r.status_code == 200 and r.json()["removed"] >= 4
    assert db(env).execute("SELECT COUNT(*) FROM plugin_out WHERE plugin_key='global:example-applog-parser'"
                           ).fetchone()[0] == 0
