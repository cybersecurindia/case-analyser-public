"""Desktop shell: embedded API server (uvicorn thread on 127.0.0.1, per-launch token), settings, recent cases,
logging and the pywebview window shared by MIRA Process and MIRA Examine (docs/DESKTOP.md)."""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import logging
import logging.handlers
import os
import secrets
import socket
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from analyser import runtime

log = logging.getLogger("analyser.desktop")
WIN = os.name == "nt"

APPS = {
    "processor": {"title": "Arcanix MIRA Process", "page": "/process/", "icon": "mira-process"},
    "examiner": {"title": "Arcanix MIRA Examine", "page": "/examine/", "icon": "mira-examine"},
}
DEFAULT_SIZE = (1440, 900)
MIN_SIZE = (1100, 700)
RECENT_MAX = 20
TITLE_SEP = " \u2014 "   # em dash


def version() -> str:
    from analyser.core.case import TOOL_VERSION
    return TOOL_VERSION


def icon_path(kind: str) -> str | None:
    """Window / taskbar icon: packaging/branding/mira-<app>.ico (bundled as branding/ in frozen builds)."""
    name = APPS[kind]["icon"] + ".ico"
    return runtime.resource("branding", name) or runtime.resource("packaging", "branding", name)


# ======================================================================
# settings + recent cases (JSON in the data dir)
# ======================================================================
class JsonStore:
    _lock = threading.Lock()

    def __init__(self, path: str, default):
        self.path = path
        self.default = default

    def load(self):
        with self._lock:
            try:
                with open(self.path, encoding="utf-8") as f:
                    v = json.load(f)
                return v if isinstance(v, type(self.default)) else self._fresh()
            except (OSError, ValueError):
                return self._fresh()

    def _fresh(self):
        return json.loads(json.dumps(self.default))

    def save(self, value):
        with self._lock:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = f"{self.path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(value, f, indent=2)
            os.replace(tmp, self.path)


class Settings(JsonStore):
    def __init__(self, data_dir: str | None = None):
        super().__init__(os.path.join(data_dir or runtime.data_dir(), "settings.json"), {})

    def get(self, *keys, default=None):
        v = self.load()
        for k in keys:
            if not isinstance(v, dict) or k not in v:
                return default
            v = v[k]
        return v

    def put(self, value, *keys):
        d = self.load()
        cur = d
        for k in keys[:-1]:
            if not isinstance(cur.get(k), dict):
                cur[k] = {}
            cur = cur[k]
        cur[keys[-1]] = value
        self.save(d)


def case_folder(path: str) -> str:
    """Normalise a case reference (the .case folder, its case.db, or a file inside it) to the case folder."""
    p = os.path.abspath(os.path.expanduser((path or "").strip().strip('"')))
    if os.path.isfile(p) and os.path.basename(p).lower() == "case.db":
        p = os.path.dirname(p)
    return p.rstrip("\\/") or p


def case_name(path: str) -> str:
    base = os.path.basename(path.rstrip("\\/"))
    fallback = base[:-5] if base.lower().endswith(".case") else base
    try:
        con = sqlite3.connect("file:" + os.path.join(path, "case.db").replace("\\", "/") + "?mode=ro", uri=True,
                              timeout=2)
        try:
            r = con.execute("SELECT value FROM case_info WHERE key='name'").fetchone()
        finally:
            con.close()
        return (r[0] if r and r[0] else fallback) or fallback
    except sqlite3.Error:
        return fallback


class Recent(JsonStore):
    """Most-recently opened cases: [{path, name, opened_at}] newest first."""

    def __init__(self, data_dir: str | None = None):
        super().__init__(os.path.join(data_dir or runtime.data_dir(), "recent.json"), [])

    def list(self, existing_only: bool = True) -> list[dict]:
        out = []
        for e in self.load():
            if not isinstance(e, dict) or not e.get("path"):
                continue
            if existing_only and not os.path.isfile(os.path.join(e["path"], "case.db")):
                continue
            out.append({"path": e["path"], "name": e.get("name") or os.path.basename(e["path"]),
                        "opened_at": e.get("opened_at") or ""})
        return out

    def add(self, path: str, name: str | None = None) -> dict:
        p = case_folder(path)
        if not os.path.isfile(os.path.join(p, "case.db")):
            raise FileNotFoundError(f"Not a case folder: {p}")
        entry = {"path": p, "name": name or case_name(p),
                 "opened_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds")}
        key = os.path.normcase(p)
        items = [e for e in self.load() if isinstance(e, dict) and os.path.normcase(e.get("path") or "") != key]
        self.save([entry] + items[: RECENT_MAX - 1])
        return entry


# ======================================================================
# logging
# ======================================================================
def setup_logging(kind: str, debug: bool = False) -> str:
    logs = os.path.join(runtime.data_dir(), "logs")
    os.makedirs(logs, exist_ok=True)
    path = os.path.join(logs, f"{kind}.log")
    root = logging.getLogger()
    if not any(getattr(h, "_ca_desktop", False) for h in root.handlers):
        h = logging.handlers.RotatingFileHandler(path, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s [%(threadName)s] %(message)s"))
        h._ca_desktop = True
        root.addHandler(h)
        if sys.stderr is not None and not runtime.is_frozen():
            sh = logging.StreamHandler(sys.stderr)
            sh.setLevel(logging.DEBUG if debug else logging.WARNING)
            sh._ca_desktop = True
            root.addHandler(sh)
    root.setLevel(logging.DEBUG if debug else logging.INFO)
    logging.getLogger("pywebview").setLevel(logging.DEBUG if debug else logging.INFO)

    def excepthook(t, v, tb):
        logging.getLogger("analyser.desktop").critical("Unhandled exception", exc_info=(t, v, tb))
    sys.excepthook = excepthook
    threading.excepthook = lambda a: logging.getLogger("analyser.desktop").error(
        "Unhandled exception in thread %s", a.thread.name if a.thread else "?",
        exc_info=(a.exc_type, a.exc_value, a.exc_traceback))
    return path


# ======================================================================
# embedded API server
# ======================================================================
def _bind(preferred: int | None) -> socket.socket:
    """Listening socket on 127.0.0.1: the remembered port if free (keeps the web origin - and therefore the
    UI's local storage - stable between launches), else a random free port."""
    for port in ([preferred] if preferred else []) + [0]:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if WIN:   # nobody else may bind the same port (would intercept the launch token)
                s.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", -5), 1)
            else:     # reuse a port of our previous launch still in TIME_WAIT
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", int(port)))
            s.listen(128)
            return s
        except OSError:
            s.close()
            if port == 0:
                raise
    raise OSError("could not bind a local port")


class Server:
    """FastAPI app (analyser.api.app.create_app) served by uvicorn in a background thread."""

    def __init__(self, workspace: str, token: str | None = None, port: int | None = None):
        self.workspace = os.path.abspath(workspace)
        self.token = token or secrets.token_urlsafe(32)
        self.preferred_port = port
        self.port: int | None = None
        self.app = None
        self._server = None
        self._thread: threading.Thread | None = None
        self._error: BaseException | None = None

    # ---------------------------------------------------------------- life
    def start(self, timeout: float = 60.0) -> Server:
        import uvicorn

        from analyser.api.app import create_app
        sock = _bind(self.preferred_port)
        self.port = sock.getsockname()[1]
        self.app = create_app(self.workspace, token=self.token)
        cfg = uvicorn.Config(self.app, log_config=None, log_level="warning", access_log=False, lifespan="on",
                             timeout_keep_alive=30, timeout_graceful_shutdown=3, use_colors=False)
        self._server = uvicorn.Server(cfg)

        def run():
            try:
                self._server.run(sockets=[sock])
            except BaseException as e:  # noqa: BLE001
                self._error = e
                log.exception("API server stopped with an error")
            finally:
                try:
                    sock.close()
                except OSError:
                    pass

        self._thread = threading.Thread(target=run, name="api-server", daemon=True)
        self._thread.start()
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self._server.started:
                break
            if not self._thread.is_alive():
                raise RuntimeError(f"API server failed to start: {self._error}")
            time.sleep(0.02)
        else:
            raise RuntimeError("API server did not start in time")
        self.request("GET", "/api/health")
        log.info("API server on 127.0.0.1:%s (workspace %s)", self.port, self.workspace)
        return self

    def stop(self, timeout: float = 10.0):
        if self._server is None:
            return
        self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout)
            if self._thread.is_alive():
                self._server.force_exit = True
                self._thread.join(3)
        self._server = None

    @property
    def state(self):
        return self.app.state.ca

    # ---------------------------------------------------------------- urls
    def url(self, path: str = "/") -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def auth_url(self, next_path: str) -> str:
        q = urllib.parse.urlencode({"t": self.token, "next": next_path})
        return self.url(f"/__auth?{q}")

    def request(self, method: str, path: str, body=None, timeout: float = 30.0):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.url(path), data=data, method=method,
                                     headers={"X-App-Token": self.token, "Content-Type": "application/json"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # never via a proxy
        try:
            with opener.open(req, timeout=timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read().decode("utf-8")).get("detail")
            except Exception:  # noqa: BLE001
                detail = None
            raise RuntimeError(detail or f"HTTP {e.code}") from None
        return json.loads(raw.decode("utf-8")) if raw else None

    def download(self, path: str, dst: str, timeout: float = 300.0) -> str:
        """GET an app URL path (e.g. /api/cases/x/items/5/content) into the file dst. Returns the
        Content-Disposition filename (or '')."""
        req = urllib.request.Request(self.url(path), headers={"X-App-Token": self.token})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        tmp = dst + ".part"
        with opener.open(req, timeout=timeout) as r, open(tmp, "wb") as f:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
            cd = r.headers.get("Content-Disposition") or ""
        os.replace(tmp, dst)
        return _cd_filename(cd)

    # --------------------------------------------------------------- cases
    def open_case(self, path: str) -> dict:
        """Register a case folder with the server (POST /api/cases/open) -> CaseSummary."""
        return self.request("POST", "/api/cases/open", {"path": case_folder(path)})

    def register_recent(self, paths: list[str]):
        """Make recent cases visible in GET /api/cases and recover their interrupted jobs."""
        from analyser.api.state import recover_jobs
        parents = set()
        ws = os.path.normcase(self.workspace)
        for p in paths:
            if os.path.normcase(os.path.dirname(os.path.abspath(p))) == ws:
                continue                     # already listed from the workspace (would show twice)
            try:
                self.state.register(p)
                parents.add(os.path.dirname(p))
            except Exception:  # noqa: BLE001 - missing drive etc.
                continue
        for parent in parents:
            if os.path.normcase(parent) != os.path.normcase(self.workspace):
                try:
                    recover_jobs(parent)
                except Exception:  # noqa: BLE001
                    log.exception("job recovery failed for %s", parent)

    def running_jobs(self) -> list[dict]:
        """Jobs that are still queued/running in any case this server knows (workspace + registered)."""
        from analyser.api.state import pid_alive
        st = self.state
        paths = {}
        try:
            for d in os.listdir(st.workspace):
                p = os.path.join(st.workspace, d)
                if d.endswith(".case") and os.path.isfile(os.path.join(p, "case.db")):
                    paths[os.path.normcase(p)] = p
        except OSError:
            pass
        for p in list(st.registered.values()):
            paths[os.path.normcase(p)] = p
        live = set(st.live_jobs)
        out = []
        for p in paths.values():
            try:
                con = sqlite3.connect("file:" + os.path.join(p, "case.db").replace("\\", "/") + "?mode=ro",
                                      uri=True, timeout=2)
                try:
                    rows = con.execute("SELECT id, kind, status, pid FROM jobs WHERE status IN ('queued','running')"
                                       ).fetchall()
                finally:
                    con.close()
            except sqlite3.Error:
                continue
            for jid, kind, status, pid in rows:
                in_process = (p, jid) in live or any(os.path.normcase(lp) == os.path.normcase(p) and lj == jid
                                                     for lp, lj in live)
                if kind == "ingest":
                    if not (pid_alive(pid) or (status == "queued" and not pid)):
                        continue
                elif not in_process:
                    continue
                out.append({"case_path": p, "case_name": case_name(p), "job_id": jid, "kind": kind,
                            "detached": kind == "ingest"})
        return out


def _cd_filename(cd: str) -> str:
    if not cd:
        return ""
    import re
    m = re.search(r"filename\*=(?:UTF-8|utf-8)''([^;]+)", cd)
    if m:
        return urllib.parse.unquote(m.group(1)).strip('"')
    m = re.search(r'filename="?([^";]+)"?', cd)
    return m.group(1) if m else ""


# ======================================================================
# command line of the desktop apps
# ======================================================================
def parse_args(kind: str, argv: list[str] | None):
    p = argparse.ArgumentParser(prog=APPS[kind]["title"].replace(" ", ""), add_help=True)
    p.add_argument("case", nargs="?", help="case folder (*.case) or its case.db to open")
    p.add_argument("--demo-data", nargs="?", const="", default=None, metavar="DIR",
                   help="generate the fictional demo dataset (default: Documents\\CaseAnalyser Demo) and exit")
    p.add_argument("--debug", action="store_true", help="developer tools + verbose log")
    p.add_argument("--gui", default=os.environ.get("ANALYSER_GUI") or None,
                   help="pywebview backend override (edgechromium, qt, gtk)")
    a, _unknown = p.parse_known_args(argv)
    a.debug = a.debug or os.environ.get("ANALYSER_DEBUG", "").strip() in ("1", "true", "yes")
    return a
