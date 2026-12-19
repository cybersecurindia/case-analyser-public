"""JS bridge exposed to the web UI as ``window.pywebview.api`` (docs/DESKTOP.md, "JS bridge").

pywebview runs every call in its own thread and passes the JSON-able return value back as a resolved Promise
(exceptions reject it). Only public methods are exposed - keep every other attribute ``_private``.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import uuid

from analyser import runtime

from . import instance
from .common import APPS, TITLE_SEP, Recent, case_folder, version

log = logging.getLogger("analyser.desktop")
WIN = os.name == "nt"

# never handed to the default application handler (evidence may be hostile)
BLOCKED_OPEN_EXT = {
    ".exe", ".com", ".scr", ".pif", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf",
    ".wsh", ".hta", ".lnk", ".url", ".msi", ".msp", ".mst", ".reg", ".cpl", ".jar", ".dll", ".sys", ".inf",
    ".application", ".appref-ms", ".gadget", ".msc", ".scf", ".chm", ".iso", ".img", ".vhd", ".vhdx", ".appx",
    ".msix", ".msixbundle", ".settingcontent-ms", ".library-ms", ".search-ms", ".xll", ".xlam", ".ppam",
    ".docm", ".xlsm", ".pptm", ".dotm", ".xltm", ".potm", ".sh", ".py", ".pyw", ".desktop", ".appimage",
}


def _dialog_result(res):
    if not res:
        return None
    if isinstance(res, (list, tuple)):
        return str(res[0]) if res else None
    return str(res)


def _file_types(filter_: str | None) -> tuple:
    """'HTML report (*.html)' or '*.zip' or 'zip' -> pywebview file_types tuple."""
    if not filter_:
        return ()
    f = filter_.strip()
    if "(" in f and f.endswith(")"):
        return (f, "All files (*.*)")
    exts = [e.strip().lstrip("*").lstrip(".") for e in f.replace(",", ";").split(";") if e.strip()]
    if not exts:
        return ()
    pats = ";".join(f"*.{e}" for e in exts)
    return (f"{exts[0].upper()} files ({pats})", "All files (*.*)")


class Bridge:
    """One instance per window (`_window` None = the main window)."""

    def __init__(self, shell, window=None):
        self._shell = shell
        self._window = window

    def _win(self):
        return self._window or self._shell.window

    # ----------------------------------------------------------- dialogs
    def pick_folder(self, title=None, initial=None):
        from webview import FileDialog
        res = self._win().create_file_dialog(FileDialog.FOLDER, directory=initial or "")
        return _dialog_result(res)

    def pick_file(self, title=None, initial=None, file_filter=None):
        """Choose one existing file (e.g. a hash-set list). file_filter like 'Hash sets (*.txt;*.csv;*.json;*.db)'."""
        from webview import FileDialog
        types = (file_filter, "All files (*.*)") if file_filter else ("All files (*.*)",)
        res = self._win().create_file_dialog(FileDialog.OPEN, directory=initial or "", allow_multiple=False,
                                             file_types=types)
        return _dialog_result(res)

    def pick_case(self):
        """Choose a .case folder (selecting its case.db or a parent with exactly one case also works)."""
        from webview import FileDialog
        start = ""
        recent = Recent(self._shell.data_dir).list()
        if recent:
            start = os.path.dirname(recent[0]["path"])
        elif os.path.isdir(runtime.default_case_dir()):
            start = runtime.default_case_dir()
        p = _dialog_result(self._win().create_file_dialog(FileDialog.FOLDER, directory=start))
        return resolve_case_pick(p)

    def save_file(self, default_name="", filter=None):  # noqa: A002 - name fixed by the JS contract
        from webview import FileDialog
        start = self._shell.settings.get("last_save_dir") or os.path.join(os.path.expanduser("~"), "Documents")
        res = _dialog_result(self._win().create_file_dialog(
            FileDialog.SAVE, directory=start if os.path.isdir(start) else "",
            save_filename=os.path.basename(default_name or ""), file_types=_file_types(filter)))
        if res:
            self._shell.settings.put(os.path.dirname(res), "last_save_dir")
        return res

    # ------------------------------------------------------------- files
    def copy_file(self, src, dst):
        return copy_file(src, dst, self._shell.server)

    def reveal(self, path):
        reveal(path)

    def open_external(self, src, name=None):
        """Open a web link in the default browser, or a local file / app URL path (/api/...) with its
        default application (downloaded to a temp folder first). Executable types are refused (False)."""
        return open_external(src, name, self._shell.server, self._shell.data_dir)

    # -------------------------------------------------------------- apps
    def open_examiner(self, case_path):
        self._shell.open_app("examiner", case_path)

    def open_processor(self, case_path=None):
        from analyser import edition
        if edition.is_reader():           # free reader edition: there is no MIRA Process
            return False
        self._shell.open_app("processor", case_path)
        return True

    # ------------------------------------------------------------ recent
    def recent_cases(self):
        return Recent(self._shell.data_dir).list()

    def add_recent(self, path):
        Recent(self._shell.data_dir).add(path)

    # -------------------------------------------------------------- info
    def app_info(self):
        return {"app": self._shell.kind, "version": version(), "data_dir": self._shell.data_dir,
                "default_case_dir": runtime.default_case_dir(), "initial_case": self._shell.initial_case,
                "frozen": runtime.is_frozen(), "platform": sys.platform, "edition": _edition()}

    def set_title(self, title):
        self._shell.set_title(title, self._win())

    # ----------------------------------------------------------- windows
    def open_window(self, url, title=None):
        """Open another window of this app on a page of the same server, e.g.
        '/examine/cases/<id>/item/<n>?popout=1'. External http(s) links go to the default browser."""
        return self._shell.open_window(url, title)

    def close_window(self):
        """Close the calling window (the main window asks first if jobs are running)."""
        w = self._win()
        if w is not None:
            _later(w.destroy)

    def exit(self):
        """Quit the application (same confirmation as closing the main window)."""
        _later(self._shell.request_exit)


def _edition() -> str:
    from analyser import edition
    return edition.edition()


def _later(fn, delay: float = 0.15):
    """Run fn shortly after this bridge call has returned its result to the page: pywebview delivers the result
    with evaluate_js, which would wait forever on a window that is already gone."""
    import threading
    t = threading.Timer(delay, fn)
    t.daemon = True
    t.start()


# ======================================================================
# GUI-free helpers (unit-tested)
# ======================================================================
def resolve_case_pick(p: str | None) -> str | None:
    if not p:
        return None
    p = case_folder(p)
    if os.path.isfile(os.path.join(p, "case.db")):
        return p
    try:
        subs = [os.path.join(p, d) for d in os.listdir(p)
                if d.lower().endswith(".case") and os.path.isfile(os.path.join(p, d, "case.db"))]
    except OSError:
        subs = []
    return subs[0] if len(subs) == 1 else p


def copy_file(src: str, dst: str, server=None) -> bool:
    """Copy a local file - or an app URL path ('/api/...', fetched from the local server) - to dst."""
    try:
        if not src or not dst:
            return False
        dst = os.path.abspath(dst)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if src.startswith("/api/") and server is not None:
            server.download(src, dst)
            return True
        src = os.path.abspath(src)
        if not os.path.isfile(src):
            return False
        if os.path.normcase(src) == os.path.normcase(dst):
            return True
        shutil.copyfile(src, dst)
        return True
    except Exception:  # noqa: BLE001
        log.exception("copy_file(%r, %r) failed", src, dst)
        return False


def reveal(path: str):
    """Show a file (selected) or folder in Explorer / the file manager."""
    if not path:
        return
    p = os.path.abspath(path)
    if not os.path.exists(p):
        p = os.path.dirname(p)
        if not os.path.exists(p):
            return
    try:
        if WIN:
            if os.path.isfile(p):
                subprocess.Popen(["explorer.exe", f"/select,{p}"])   # noqa: S603
            else:
                os.startfile(p)  # type: ignore[attr-defined]  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", p] if os.path.isfile(p) else ["open", p])
        else:
            subprocess.Popen(["xdg-open", p if os.path.isdir(p) else os.path.dirname(p)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception:  # noqa: BLE001
        log.exception("reveal(%r) failed", path)


def _open_default(path: str):
    if WIN:
        os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def safe_to_open(name: str) -> bool:
    ext = os.path.splitext(name or "")[1].lower()
    return bool(ext) and ext not in BLOCKED_OPEN_EXT


def open_external(src: str, name: str | None, server=None, data_dir: str | None = None) -> bool:
    try:
        if not src:
            return False
        if src.startswith(("http://", "https://")) and not src.startswith(("http://127.0.0.1", "http://localhost")):
            import webbrowser
            return bool(webbrowser.open(src))
        if src.startswith("/api/") and server is not None:
            base = os.path.join(data_dir or runtime.data_dir(), "tmp", "open", uuid.uuid4().hex[:12])
            os.makedirs(base, exist_ok=True)
            tmp = os.path.join(base, "download")
            fname = server.download(src, tmp) or name or "file"
            fname = os.path.basename(name or fname).strip() or "file"
            fname = "".join("_" if c in '<>:"/\\|?*' or ord(c) < 32 else c for c in fname)
            if not safe_to_open(fname):
                os.remove(tmp)
                return False
            target = os.path.join(base, fname)
            os.replace(tmp, target)
            _open_default(target)
            return True
        p = os.path.abspath(src)
        if os.path.isdir(p):
            _open_default(p)
            return True
        if os.path.isfile(p) and safe_to_open(p):
            _open_default(p)
            return True
        return False
    except Exception:  # noqa: BLE001
        log.exception("open_external(%r) failed", src)
        return False


def cleanup_tmp(data_dir: str, max_age_s: float = 86400.0):
    """Remove temp copies opened in external applications more than a day ago."""
    import time
    base = os.path.join(data_dir, "tmp", "open")
    try:
        for d in os.listdir(base):
            p = os.path.join(base, d)
            if time.time() - os.path.getmtime(p) > max_age_s:
                shutil.rmtree(p, ignore_errors=True)
    except OSError:
        pass


def launch_app(kind: str, case_path: str | None = None, data_dir: str | None = None) -> str:
    """Forward to the running instance of `kind`, or start it. Returns 'forwarded' | 'started'."""
    msg = {"cmd": "open", "path": case_folder(case_path) if case_path else None}
    if instance.read_info(kind, data_dir) and instance.send(kind, msg, timeout=2.0, data_dir=data_dir):
        return "forwarded"
    cmd = runtime.app_executable(kind) + ([case_folder(case_path)] if case_path else [])
    env = runtime.child_env()
    if data_dir:
        env["ANALYSER_DATA_DIR"] = data_dir
    runtime.popen_detached(cmd, cwd=runtime.app_dir(), env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return "started"


def window_title(kind: str, title: str | None) -> str:
    app = APPS[kind]["title"]
    t = (title or "").strip()
    if not t or t == app:
        return app
    if t.startswith(app):
        return t
    if t.endswith(TITLE_SEP + app):          # "<item> — <app>" from a pop-out page: do not name the app twice
        t = t[: -len(TITLE_SEP + app)]
    return f"{app}{TITLE_SEP}{t}"

