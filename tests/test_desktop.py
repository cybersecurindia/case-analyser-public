"""Desktop shell (analyser/runtime.py, analyser/desktop/*, desktop parts of analyser/api/app.py) - GUI-free tests."""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest
from fastapi.testclient import TestClient

import analyser.api.app as app_mod
from analyser import runtime
from analyser.api.app import create_app
from analyser.core.case import Case
from analyser.desktop import bridge, common, instance, shell

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    d = tmp_path / "appdata"
    monkeypatch.setenv("ANALYSER_DATA_DIR", str(d))
    monkeypatch.setenv("ANALYSER_CASE_DIR", str(tmp_path / "Cases"))
    return str(d)


def make_case(parent, name="Desk Case") -> str:
    c = Case.create(str(parent), name, "", "tester")
    p = c.path
    c.close()
    return p


def _open(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with op.open(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


# ====================================================================== auth
def test_auth_middleware_desktop_mode(tmp_path):
    app = create_app(str(tmp_path / "ws"), token="s3cret-token")
    with TestClient(app) as client:
        r = client.get("/api/health")
        assert r.status_code == 401 and "Not authorised" in r.json()["detail"]
        assert client.get("/api/cases").status_code == 401
        assert client.get("/api/health", headers={"X-App-Token": "wrong"}).status_code == 401
        assert client.get("/api/health", headers={"X-App-Token": "s3cret-token"}).json()["desktop"] is True
        assert client.get("/api/health", headers={"Cookie": "ca_token_4711=s3cret-token"}).status_code == 200
        assert client.get("/api/health", headers={"Cookie": "ca_token_4711=nope"}).status_code == 401
        assert client.get("/__auth", params={"t": "bad", "next": "/process/"},
                          follow_redirects=False).status_code == 401
        r = client.get("/__auth", params={"t": "s3cret-token", "next": "/examine/?case=abc"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/examine/?case=abc"
        sc = r.headers["set-cookie"].lower()
        assert "ca_token" in sc and "httponly" in sc and "samesite=strict" in sc and "path=/" in sc
        assert client.get("/api/health").status_code == 200          # cookie now held by the client
        # open redirects are refused
        for bad in ("//evil.example/x", "https://evil.example", "\\\\evil", "/ok\r\nx"):
            r = client.get("/__auth", params={"t": "s3cret-token", "next": bad}, follow_redirects=False)
            assert r.headers["location"] == "/"
        # non-API pages need no token (they hold no data)
        assert client.get("/examine/").status_code == 200


def test_dev_mode_stays_open(tmp_path):
    with TestClient(create_app(str(tmp_path / "ws"))) as client:
        h = client.get("/api/health").json()
        assert h["ok"] is True and h["desktop"] is False
        r = client.get("/__auth", params={"t": "anything", "next": "/process/"}, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/process/" and "set-cookie" not in r.headers


def test_multipage_static_serving(tmp_path, monkeypatch):
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "examine.html").write_text("<html>EXAMINE</html>")
    (static / "process.html").write_text("<html>PROCESS</html>")
    (static / "assets" / "a.js").write_text("1")
    monkeypatch.setattr(app_mod, "STATIC_DIR", str(static))
    with TestClient(create_app(str(tmp_path / "ws"))) as client:
        assert "MIRA Process" in client.get("/").text and "/examine/" in client.get("/").text   # dev index
        assert client.get("/examine/").text == "<html>EXAMINE</html>"
        assert client.get("/examine/cases/x/overview").text == "<html>EXAMINE</html>"
        assert client.get("/process/", params={"case": "x"}).text == "<html>PROCESS</html>"
        assert client.get("/process/jobs/3").text == "<html>PROCESS</html>"
        r = client.get("/examine?case=abc", follow_redirects=False)
        assert r.status_code == 307 and r.headers["location"] == "/examine/?case=abc"
        assert client.get("/assets/a.js").text == "1"
        assert client.get("/assets/nope.js").status_code == 404
        assert client.get("/api/health").json()["ui_built"] is True


# =================================================================== runtime
def test_ingest_command_source_and_frozen(monkeypatch):
    cmd = runtime.ingest_command("C:/cases/A.case", 7)
    assert cmd == [sys.executable, "-m", "analyser", "ingest-job", "--case", "C:/cases/A.case", "--job", "7"]
    env = runtime.child_env()
    assert env["PYTHONPATH"].split(os.pathsep)[0] == ROOT and "PYINSTALLER_RESET_ENVIRONMENT" not in env
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", os.path.join("X:", os.sep, "app", "CaseProcessor.exe"))
    assert runtime.ingest_command("C:/cases/A.case", 7) == [sys.executable, "--ingest-job", "C:/cases/A.case", "7"]
    assert runtime.child_env()["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert runtime.app_dir() == os.path.join("X:", os.sep, "app")
    exe = runtime.app_executable("examiner")[0]
    assert os.path.basename(exe).startswith("CaseExaminer") and os.path.dirname(exe) == runtime.app_dir()


def test_app_executable_source():
    cmd = runtime.app_executable("processor")
    assert cmd[-3:] == ["-m", "analyser", "processor"]


def test_data_and_case_dirs(tmp_path, data_dir):
    assert runtime.data_dir() == os.path.abspath(data_dir) and os.path.isdir(data_dir)
    assert runtime.default_case_dir() == os.path.abspath(str(tmp_path / "Cases"))


def test_setup_tools_env(tmp_path, monkeypatch):
    exe = ".exe" if os.name == "nt" else ""
    tools = tmp_path / "app" / "tools"
    (tools / "Tesseract-OCR" / "tessdata").mkdir(parents=True)
    (tools / "7-Zip").mkdir()
    (tools / "Tesseract-OCR" / f"tesseract{exe}").write_bytes(b"x")
    (tools / "7-Zip" / f"7z{exe}").write_bytes(b"x")
    for lang in ("eng", "hin"):
        (tools / "Tesseract-OCR" / "tessdata" / f"{lang}.traineddata").write_bytes(b"0" * 120_000)
    monkeypatch.setattr(runtime, "tools_dirs", lambda: [str(tools)])
    env = {}
    done = runtime.setup_tools_env(env)
    assert env["ANALYSER_TESSERACT"] == str(tools / "Tesseract-OCR" / f"tesseract{exe}")
    assert env["TESSDATA_PREFIX"] == str(tools / "Tesseract-OCR" / "tessdata")
    assert env["ANALYSER_7Z"] == str(tools / "7-Zip" / f"7z{exe}") and done == env
    # values the user set are never overridden
    env2 = {"ANALYSER_7Z": "/custom/7z", "ANALYSER_TESSERACT": "/custom/tess"}
    runtime.setup_tools_env(env2)
    assert env2["ANALYSER_7Z"] == "/custom/7z" and env2["ANALYSER_TESSERACT"] == "/custom/tess"
    assert "TESSDATA_PREFIX" not in env2      # bundled tessdata only goes with the bundled engine


def test_run_internal_dispatch(monkeypatch, tmp_path):
    calls = []
    import analyser.ingest as ingest_pkg
    monkeypatch.setattr(ingest_pkg, "run_job", lambda c, j: calls.append((c, j)))
    assert runtime.run_internal([]) is None and runtime.run_internal(["processor"]) is None
    assert runtime.run_internal(["--ingest-job", str(tmp_path), "5"]) == 0
    assert calls == [(str(tmp_path), 5)]
    assert runtime.run_internal(["--ingest-job"]) == 2


def test_main_dispatches_desktop_and_frozen_forms(monkeypatch):
    import analyser.__main__ as cli
    seen = []
    monkeypatch.setattr(shell, "main", lambda kind, argv: seen.append((kind, argv)) or 0)
    assert cli.main(["examiner", "D:/x.case", "--debug"]) == 0
    assert cli.main(["processor"]) == 0
    assert seen == [("examiner", ["D:/x.case", "--debug"]), ("processor", [])]
    monkeypatch.setattr(runtime, "run_internal", lambda argv: 3 if argv[:1] == ["--ingest-job"] else None)
    assert cli.main(["--ingest-job", "c", "1"]) == 3


def test_ingest_job_frozen_form_end_to_end(tmp_path):
    """`python -m analyser --ingest-job CASE JOB` (the form a frozen exe receives) runs a real ingest."""
    from analyser.ingest import add_evidence
    src = tmp_path / "ev"
    (src / "d").mkdir(parents=True)
    (src / "d" / "a.txt").write_text("hello desktop shell")
    path = make_case(tmp_path / "cases")
    c = Case(path)
    _, job = add_evidence(c, str(src), "ev", None, {"workers": 1}, "t")
    c.close()
    p = subprocess.run(runtime.ingest_command(path, job)[:2] + ["analyser", "--ingest-job", path, str(job)],
                       cwd=ROOT, env=runtime.child_env(), capture_output=True, text=True, timeout=180)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "[runtime] ingest job" in p.stdout
    con = sqlite3.connect(os.path.join(path, "case.db"))
    assert con.execute("SELECT status FROM jobs WHERE id=?", (job,)).fetchone()[0] == "done"
    con.close()


def test_spawn_ingest_uses_runtime(monkeypatch, tmp_path):
    import analyser.api.routes.cases as cases_mod
    seen = {}

    class P:
        pid = 999

    def fake_popen(cmd, **kw):
        seen["cmd"], seen["kw"] = cmd, kw
        return P()
    monkeypatch.setattr(runtime, "popen_detached", fake_popen)
    case_path = str(tmp_path / "C.case")
    os.makedirs(case_path)
    assert cases_mod.spawn_ingest(case_path, 4) == 999
    assert seen["cmd"] == runtime.ingest_command(case_path, 4)
    assert seen["kw"]["cwd"] == ROOT and "PYTHONPATH" in seen["kw"]["env"]
    assert os.path.isfile(os.path.join(case_path, "logs", "ingest-4.log"))
    kw = runtime.detached_popen_kwargs()
    assert (kw.get("creationflags", 0) & runtime.CREATE_NO_WINDOW) if os.name == "nt" else kw["start_new_session"]


def test_ensure_stdio(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    log = tmp_path / "logs" / "c.log"
    runtime.ensure_stdio(str(log))
    print("hello from a windowless process")
    sys.stderr.write("err line\n")
    sys.stdout.flush()
    assert "hello from a windowless process" in log.read_text() and "err line" in log.read_text()


@pytest.mark.slow
def test_self_test_source_mode(tmp_path):
    pytest.importorskip("webview")
    out = tmp_path / "st.json"
    assert runtime.run_internal(["--self-test", str(out)]) == 0
    rep = json.loads(out.read_text())
    assert rep["ok"] is True and rep["ingest"]["status"] == "done" and rep["ingest"]["nested"] >= 2


# ==================================================================== bridge
def test_recent_cases(tmp_path, data_dir):
    a, b = make_case(tmp_path / "c1", "Alpha"), make_case(tmp_path / "c2", "Bravo")
    rec = common.Recent()
    assert rec.list() == []
    rec.add(os.path.join(a, "case.db"))            # case.db is normalised to its folder
    rec.add(b)
    rec.add(a)                                      # moves to the top, no duplicate
    items = rec.list()
    assert [i["path"] for i in items] == [a, b] and items[0]["name"] == "Alpha" and items[0]["opened_at"]
    with pytest.raises(FileNotFoundError):
        rec.add(str(tmp_path))
    os.remove(os.path.join(b, "case.db"))           # missing cases are hidden, not forgotten
    assert [i["path"] for i in rec.list()] == [a]
    assert len(rec.list(existing_only=False)) == 2
    for i in range(30):
        rec.add(make_case(tmp_path / "many", f"C{i}"))
    assert len(rec.load()) == common.RECENT_MAX
    # the JS bridge object delegates to the same store
    br = bridge.Bridge(type("S", (), {"data_dir": data_dir, "kind": "examiner", "initial_case": None})())
    assert br.recent_cases()[0]["name"] == "C29"
    br.add_recent(a)
    assert br.recent_cases()[0]["path"] == a
    info = br.app_info()
    assert info["app"] == "examiner" and info["data_dir"] == data_dir and info["default_case_dir"] and info["version"]


def test_bridge_is_safe_to_expose():
    """pywebview exposes every public attribute: only the contract methods may be public."""
    public = {n for n in dir(bridge.Bridge) if not n.startswith("_")}
    assert public == {"pick_folder", "pick_file", "pick_case", "save_file", "copy_file", "reveal", "open_external",
                      "open_examiner", "open_processor", "recent_cases", "add_recent", "app_info", "set_title",
                      "open_window", "close_window", "exit"}
    b = bridge.Bridge(object())
    assert all(k.startswith("_") for k in vars(b))


def test_copy_file_local_and_app_url(tmp_path):
    src = tmp_path / "a.bin"
    src.write_bytes(b"abc" * 1000)
    dst = tmp_path / "out" / "sub" / "b.bin"
    assert bridge.copy_file(str(src), str(dst)) is True and dst.read_bytes() == src.read_bytes()
    assert bridge.copy_file(str(tmp_path / "missing"), str(dst)) is False
    assert bridge.copy_file("", str(dst)) is False

    class FakeServer:
        def download(self, path, target):
            assert path == "/api/cases/x/items/1/content"
            with open(target, "wb") as f:
                f.write(b"native")
            return "n.pdf"
    dst2 = tmp_path / "dl" / "n.pdf"
    assert bridge.copy_file("/api/cases/x/items/1/content", str(dst2), FakeServer()) is True
    assert dst2.read_bytes() == b"native"


def test_bridge_helpers(tmp_path):
    case = make_case(tmp_path / "parent", "Only")
    assert bridge.resolve_case_pick(case) == case
    assert bridge.resolve_case_pick(os.path.join(case, "case.db")) == case
    assert bridge.resolve_case_pick(str(tmp_path / "parent")) == case      # parent holding exactly one case
    assert bridge.resolve_case_pick(None) is None
    assert bridge.window_title("examiner", "Silver Harbour") == "Arcanix MIRA Examine \u2014 Silver Harbour"
    assert bridge.window_title("examiner", "") == "Arcanix MIRA Examine"
    assert bridge.window_title("processor", "Arcanix MIRA Process \u2014 X") == "Arcanix MIRA Process \u2014 X"
    # pop-out pages title themselves "<item> — <app>": the app is not named twice
    assert bridge.window_title("examiner", "mail.eml \u2014 Arcanix MIRA Examine") == "Arcanix MIRA Examine \u2014 mail.eml"
    assert bridge.safe_to_open("report.pdf") and bridge.safe_to_open("a.DOCX")
    assert not bridge.safe_to_open("evil.exe") and not bridge.safe_to_open("x.lnk") and not bridge.safe_to_open("noext")
    assert bridge._file_types("HTML report (*.html)") == ("HTML report (*.html)", "All files (*.*)")
    assert bridge._file_types("zip") == ("ZIP files (*.zip)", "All files (*.*)")
    assert bridge._file_types(None) == ()
    assert bridge.open_external("", None) is False
    assert bridge.open_external(str(tmp_path / "x.exe"), None) is False


def test_launch_app_forwards_to_running_instance(tmp_path, data_dir, monkeypatch):
    got = []
    inst = instance.SingleInstance("examiner", data_dir)
    assert inst.acquire()
    inst.listen(got.append)
    case = make_case(tmp_path / "p")
    monkeypatch.setattr(runtime, "popen_detached", lambda *a, **k: pytest.fail("must not start a new process"))
    try:
        assert bridge.launch_app("examiner", os.path.join(case, "case.db"), data_dir) == "forwarded"
        for _ in range(50):
            if got:
                break
            time.sleep(0.05)
        assert got == [{"cmd": "open", "path": case}]
    finally:
        inst.release()
    started = []
    monkeypatch.setattr(runtime, "popen_detached", lambda cmd, **k: started.append((cmd, k)))
    assert bridge.launch_app("processor", None, data_dir) == "started"
    assert started[0][0] == runtime.app_executable("processor") and started[0][1]["env"]["ANALYSER_DATA_DIR"] == data_dir


# ============================================================ single instance
def test_single_instance_and_forwarding(data_dir):
    first = instance.SingleInstance("examiner", data_dir)
    assert first.acquire() is True
    second = instance.SingleInstance("examiner", data_dir)
    assert second.acquire() is False                       # already running
    assert instance.is_running("examiner", data_dir) and not instance.is_running("processor", data_dir)
    assert instance.send("examiner", {"cmd": "open"}, timeout=0, data_dir=data_dir) is False   # not listening yet
    got = []
    port = first.listen(got.append)
    info = instance.read_info("examiner", data_dir)
    assert info["port"] == port and info["pid"] == os.getpid()
    assert instance.send("examiner", {"cmd": "open", "path": "/x/y.case"}, data_dir=data_dir) is True
    for _ in range(50):
        if got:
            break
        time.sleep(0.05)
    assert got == [{"cmd": "open", "path": "/x/y.case"}]
    # a client without the token is refused
    with socket.create_connection(("127.0.0.1", port), timeout=3) as c:
        c.sendall(b'{"token": "bad", "cmd": "open", "path": "/evil"}\n')
        assert c.recv(16).startswith(b"denied")
    time.sleep(0.1)
    assert len(got) == 1
    first.release()
    assert instance.read_info("examiner", data_dir) is None
    third = instance.SingleInstance("examiner", data_dir)
    assert third.acquire() is True
    third.release()


# =============================================================== shell logic
def test_fit_geometry():
    g = shell.fit_geometry({}, [(0, 0, 1920, 1080)])
    assert (g["width"], g["height"]) == (1440, 900) and "x" not in g and g["maximized"] is False
    g = shell.fit_geometry({"width": 3000, "height": 2000, "x": 100, "y": 50, "maximized": True}, [(0, 0, 1366, 768)])
    assert g["width"] <= 1366 and g["height"] <= 768 and (g["x"], g["y"]) == (100, 50) and g["maximized"]
    g = shell.fit_geometry({"width": 500, "height": 300, "x": 5000, "y": 50}, [(0, 0, 1920, 1080)])
    assert (g["width"], g["height"]) == common.MIN_SIZE and "x" not in g        # off-screen: centred instead
    g = shell.fit_geometry({"x": 2000, "y": 100}, [(0, 0, 1920, 1080), (1920, 0, 1920, 1080)])
    assert g["x"] == 2000                                                       # second monitor


def test_close_warning():
    ingest = {"case_path": "/c", "case_name": "Silver", "job_id": 3, "kind": "ingest", "detached": True}
    export = {"case_path": "/c", "case_name": "Silver", "job_id": 4, "kind": "export", "detached": False}
    assert shell.close_warning("processor", []) is None
    msg = shell.close_warning("processor", [ingest])
    assert "Silver" in msg and "continues in the background" in msg and msg.endswith("Close anyway?")
    assert shell.close_warning("examiner", [ingest]) is None        # the examiner does not own ingest jobs
    assert "interrupted" in shell.close_warning("examiner", [export])


def test_settings_store(data_dir):
    s = common.Settings()
    assert s.get("windows", "examiner", default={}) == {}
    s.put({"width": 1500}, "windows", "examiner")
    s.put(51234, "ports", "examiner")
    assert common.Settings().get("windows", "examiner") == {"width": 1500}
    assert common.Settings().get("ports", "examiner") == 51234
    with open(s.path, "w") as f:
        f.write("{corrupt")
    assert common.Settings().get("ports", "examiner") is None


# ========================================================== embedded server
def test_embedded_server(tmp_path, data_dir):
    ws = tmp_path / "Cases"
    inside = make_case(ws, "Inside")
    outside = make_case(tmp_path / "elsewhere", "Outside")
    srv = common.Server(str(ws)).start()
    try:
        assert _open(srv.url("/api/health"))[0] == 401
        st, body = _open(srv.url("/api/health"), {"X-App-Token": srv.token})
        assert st == 200 and json.loads(body)["desktop"] is True
        assert srv.auth_url("/examine/?case=a").startswith(f"http://127.0.0.1:{srv.port}/__auth?t=")
        srv.register_recent([inside, outside])
        ids = {c["path"]: c["id"] for c in srv.request("GET", "/api/cases")}
        assert set(ids) == {inside, outside}                       # each case listed once
        summary = srv.open_case(os.path.join(outside, "case.db"))
        assert summary["path"] == outside and summary["id"] == ids[outside]
        with pytest.raises(RuntimeError, match="Not a case folder"):
            srv.open_case(str(tmp_path))
        assert srv.running_jobs() == []
        con = sqlite3.connect(os.path.join(outside, "case.db"))
        con.execute("INSERT INTO jobs(kind, status, pid, params) VALUES ('ingest','running',?,'{}')", (os.getpid(),))
        con.execute("INSERT INTO jobs(kind, status, pid, params) VALUES ('ingest','running',?,'{}')", (2 ** 22 + 7,))
        con.commit()
        con.close()
        jobs = srv.running_jobs()
        assert len(jobs) == 1 and jobs[0]["case_name"] == "Outside" and jobs[0]["detached"] is True
    finally:
        srv.stop()
    assert not srv._thread.is_alive()


def test_server_reuses_remembered_port(tmp_path):
    s1 = common.Server(str(tmp_path / "ws")).start()
    port = s1.port
    s1.stop()
    s2 = common.Server(str(tmp_path / "ws"), port=port).start()
    try:
        assert s2.port == port
    finally:
        s2.stop()
