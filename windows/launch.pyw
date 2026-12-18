"""Start Case Processor or Case Examiner from a source installation.

Used by the Start-menu / desktop shortcuts created by windows/install.ps1:
    pythonw.exe windows\\launch.pyw processor|examiner [case_path]

* Runs the desktop app (analyser.desktop.<app>) when the desktop shell and pywebview are available.
* Otherwise falls back to the browser UI (local server on 127.0.0.1:8765) so the shortcut always works.
* pythonw has no console: stdout/stderr go to %LOCALAPPDATA%\\CaseAnalyser\\launch.log and any startup
  error is shown in a message box instead of failing silently.
"""
from __future__ import annotations

import importlib.util
import os
import runpy
import socket
import subprocess
import sys
import time
import traceback
import webbrowser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.local/share"), "CaseAnalyser")
LOG = os.path.join(DATA, "launch.log")
BROWSER_PORT = 8765


def _setup_io() -> None:
    os.makedirs(DATA, exist_ok=True)
    if sys.stdout is None or sys.stderr is None:  # pythonw.exe
        f = open(LOG, "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stdout or f
        sys.stderr = sys.stderr or f


def log(msg: str) -> None:
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + msg + "\n")
    except OSError:
        pass


def message_box(text: str, title: str = "Case Analyser") -> None:
    if os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)
    else:
        print(f"{title}: {text}", file=sys.stderr)


def _port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def _edition() -> str:
    """'reader' (free Case Examiner) or 'full': env CASE_ANALYSER_EDITION, else <install>\\edition.txt."""
    ed = (os.environ.get("CASE_ANALYSER_EDITION") or "").strip().lower()
    if not ed:
        try:
            with open(os.path.join(ROOT, "edition.txt"), encoding="ascii", errors="ignore") as f:
                ed = f.readline().strip().lower()
        except OSError:
            ed = ""
    return "reader" if ed == "reader" else "full"


def _tools_env() -> None:
    """Point the engine at the portable tools setup placed in <install>\\tools (never overrides user settings)."""
    for var, rel in (("ANALYSER_TESSERACT", ("tools", "Tesseract-OCR", "tesseract.exe")),
                     ("ANALYSER_7Z", ("tools", "7-Zip", "7z.exe"))):
        p = os.path.join(ROOT, *rel)
        if not os.environ.get(var) and os.path.isfile(p):
            os.environ[var] = p


def browser_mode(app: str) -> None:
    if not _port_open(BROWSER_PORT):
        ws = os.path.join(ROOT, "cases")
        os.makedirs(ws, exist_ok=True)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with open(LOG, "a", encoding="utf-8") as out:
            subprocess.Popen([sys.executable, "-m", "analyser", "serve", "--workspace", ws, "--port", str(BROWSER_PORT)],
                             cwd=ROOT, stdout=out, stderr=out, stdin=subprocess.DEVNULL, creationflags=flags)
        for _ in range(80):
            if _port_open(BROWSER_PORT):
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("the local server did not start")
    page = "/process/" if app == "processor" else "/examine/"
    webbrowser.open(f"http://127.0.0.1:{BROWSER_PORT}{page}")


def main() -> None:
    _setup_io()
    os.chdir(ROOT)
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    app = (sys.argv[1] if len(sys.argv) > 1 else "examiner").lower()
    if app not in ("processor", "examiner"):
        app = "examiner"
    if app == "processor" and _edition() == "reader":
        message_box("This is the free Case Examiner (reader edition).\n\n"
                    "Creating and processing cases needs the full Case Analyser.", "Case Examiner")
        app = "examiner"
    _tools_env()
    extra = sys.argv[2:]
    mod = f"analyser.desktop.{app}"
    try:
        desktop = importlib.util.find_spec("webview") is not None and importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError):
        desktop = False
    log(f"start {app} ({'desktop' if desktop else 'browser fallback'}) {extra}")
    if desktop:
        sys.argv = [mod, *extra]
        try:
            runpy.run_module(mod, run_name="__main__", alter_sys=True)
            return
        except SystemExit:
            raise
        except BaseException:  # noqa: BLE001 - desktop window failed (e.g. WebView2 missing): use the browser
            log("desktop start failed, falling back to browser:\n" + traceback.format_exc())
    browser_mode(app)


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001
        log(traceback.format_exc())
        message_box(f"Case Analyser could not start.\n\nDetails were written to:\n{LOG}\n\n"
                    f"{traceback.format_exc(limit=1).strip().splitlines()[-1]}")
