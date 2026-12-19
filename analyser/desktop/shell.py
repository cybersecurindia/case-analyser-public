"""The desktop window of Arcanix MIRA Process / MIRA Examine (pywebview: WebView2 on Windows, Qt/GTK elsewhere).

Start-up: single-instance check (forward the case path to a running instance and exit) -> launch splash
(analyser/desktop/splash.py) -> API server thread on 127.0.0.1 -> window loading ``/__auth?t=<token>&next=<page>``
-> GUI loop (with the splash, the engine start and the main window run from the splash's boot thread, so the GUI
loop is already running and the splash animates meanwhile). On close: optional warning about running jobs (ingest
processes are detached and keep running), window geometry saved, server stopped gracefully.
"""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
import urllib.parse

from analyser import runtime

from . import bridge as br
from . import instance, splash, winicon
from .common import (
    APPS,
    DEFAULT_SIZE,
    MIN_SIZE,
    Recent,
    Server,
    Settings,
    case_folder,
    icon_path,
    parse_args,
    setup_logging,
    version,
)

log = logging.getLogger("analyser.desktop")
WIN = os.name == "nt"

# Safety net injected into every page: links/window.open to *this* server in a new window would otherwise go to
# the system browser (which has no session cookie). They are routed to the bridge instead: /api/... resources open
# in their default application (open_external), app pages in a new app window (open_window).
LINK_GUARD_JS = r"""
(function () {
  if (window.__caDesktopGuard) return; window.__caDesktopGuard = true;
  function api() { return window.pywebview && window.pywebview.api; }
  function local(u) {
    try { var x = new URL(u, location.href); return (x.origin === location.origin && /^https?:$/.test(x.protocol)) ? x : null; }
    catch (e) { return null; }
  }
  function route(u) {
    var s = String(u || '');
    if (s.indexOf('blob:') === 0) {   // e.g. a generated report: save it via the download flow
      var a = document.createElement('a'); a.href = s; a.download = ''; document.body.appendChild(a); a.click(); a.remove();
      return true;
    }
    var x = local(s);
    if (!x || !api()) return false;
    var p = x.pathname + x.search;
    if (p.indexOf('/api/') === 0) { if (!api().open_external) return false; api().open_external(p, null); }
    else { if (!api().open_window) return false; api().open_window(p + x.hash, document.title); }
    return true;
  }
  document.addEventListener('click', function (e) {
    var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
    if (!a || a.hasAttribute('download')) return;
    if ((a.target === '_blank' || e.ctrlKey || e.shiftKey || e.metaKey) && route(a.href)) { e.preventDefault(); e.stopPropagation(); }
  }, true);
  var orig = window.open;
  window.open = function (u) { if (u && route(u)) return null; return orig.apply(window, arguments); };
})();
"""


class Shell:
    def __init__(self, kind: str, data_dir: str | None = None):
        if kind not in APPS:
            raise ValueError(kind)
        self.kind = kind
        self.title = APPS[kind]["title"]
        self.page = APPS[kind]["page"]
        self.data_dir = data_dir or runtime.data_dir()
        self.settings = Settings(self.data_dir)
        self.server: Server | None = None
        self.window = None
        self.initial_case: str | None = None
        self.instance: instance.SingleInstance | None = None
        self._geom = dict(self.settings.get("windows", kind, default={}) or {})
        self._maximized = bool(self._geom.get("maximized"))
        self._closing_ok = False
        self.popouts: list = []
        self.splash = splash.Splash(kind)

    # ================================================================ run
    def run(self, argv: list[str] | None = None) -> int:
        # pythonw.exe / windowed PyInstaller exe: sys.stdout/sys.stderr are None -> any print, argparse message or
        # library write would crash. Redirect them to a log file before anything else (uvicorn included).
        runtime.ensure_stdio(os.path.join(self.data_dir, "logs", f"{self.kind}-console.log"))
        args = parse_args(self.kind, argv)
        if args.demo_data is not None:
            from .demo import run_demo
            return run_demo(args.demo_data or runtime.default_demo_dir(), gui=args.gui)
        if args.gui:
            os.environ["PYWEBVIEW_GUI"] = args.gui    # also used by webview.screens before start()
        logfile = setup_logging(self.kind, args.debug)
        log.info("%s %s starting (frozen=%s, python %s, argv=%r)", self.title, version(), runtime.is_frozen(),
                 sys.version.split()[0], argv)
        runtime.setup_tools_env()
        case_arg = case_folder(args.case) if args.case else None

        self.instance = instance.SingleInstance(self.kind, self.data_dir)
        if not self.instance.acquire():
            if instance.send(self.kind, {"cmd": "open", "path": case_arg}, timeout=15, data_dir=self.data_dir):
                log.info("forwarded to the running instance: %r", case_arg)
                return 0
            splash.pyi_close()
            message_box(self.title, f"{self.title} is already running but does not respond.\n\n"
                                    f"Close it (or end it in Task Manager) and try again.\n\nLog: {logfile}")
            return 1
        try:
            return self._run_gui(args, case_arg, logfile)
        finally:
            self.instance.release()

    def _run_gui(self, args, case_arg, logfile) -> int:
        try:
            import webview
        except Exception as e:  # noqa: BLE001
            log.exception("pywebview not available")
            splash.pyi_close()
            message_box(self.title, f"The window component could not be loaded:\n{e}\n\n"
                                    f"Install it with: pip install pywebview\n\nLog: {logfile}")
            return 1
        webview.settings["ALLOW_DOWNLOADS"] = True            # plain <a download> keeps working (Save dialog)
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = True
        # Launch splash (analyser/desktop/splash.py): shown while the engine starts and the main window loads.
        # Without it (disabled, or it could not be created) the start-up below runs before the GUI loop, as before.
        self.splash = splash.Splash(self.kind)
        with_splash = self.splash.create(webview, version())
        rc = {"code": 0}
        if not with_splash and not self._prepare_main(webview, args, case_arg, logfile):
            return 1

        def boot():          # GUI loop running (splash on screen): start the engine, then open the main window
            try:
                if not self._prepare_main(webview, args, case_arg, logfile):
                    rc["code"] = 1
            except Exception:  # noqa: BLE001
                log.exception("start-up failed")
                rc["code"] = 1
            if rc["code"]:
                self.splash.close()

        storage = os.path.join(self.data_dir, "webview", self.kind)
        os.makedirs(storage, exist_ok=True)
        icon = icon_path(self.kind)
        # Windows/WebView2: one persistent profile shared by all windows of the app (local storage survives
        # restarts). pywebview's Qt backend creates one *named* profile per window, and Qt cannot run two profiles
        # on the same storage path (pop-out windows break) - so the Linux/macOS development backends run private.
        private = not WIN
        try:
            webview.start(boot if with_splash else None, gui=args.gui or None, debug=args.debug,
                          private_mode=private, storage_path=storage, icon=icon)
        except Exception as e:  # noqa: BLE001
            log.exception("GUI failed")
            splash.pyi_close()
            hint = ("\n\nArcanix MIRA needs the Microsoft Edge WebView2 Runtime:\n"
                    "https://developer.microsoft.com/microsoft-edge/webview2/") if WIN else ""
            message_box(self.title, f"The application window could not be opened:\n{e}{hint}\n\nLog: {logfile}")
            return 1
        finally:
            splash.pyi_close()
            self._save_geometry()
            if self.server is not None:
                self.server.stop()
            log.info("%s closed", self.title)
        return rc["code"]

    def _prepare_main(self, webview, args, case_arg, logfile) -> bool:
        """Start the local engine and create the main window (before the GUI loop, or from the splash's boot
        thread once it runs). False after an error that was already reported to the user."""
        self.splash.status("Starting the local engine\u2026")
        try:
            self.server = Server(runtime.default_case_dir(), port=self.settings.get("ports", self.kind)).start()
        except Exception as e:  # noqa: BLE001
            log.exception("server start failed")
            self.splash.close()
            message_box(self.title, f"{self.title} could not start its local engine:\n{e}\n\nLog: {logfile}")
            return False
        self.settings.put(self.server.port, "ports", self.kind)
        def background():
            # recent cases may sit on slow / disconnected drives: never delay the window for them
            try:
                self.server.register_recent([e["path"] for e in Recent(self.data_dir).list()])
            except Exception:  # noqa: BLE001
                log.exception("registering recent cases failed")
            br.cleanup_tmp(self.data_dir)
        threading.Thread(target=background, name="startup", daemon=True).start()

        next_path, title = self.page, self.title
        if case_arg:
            self.splash.status("Opening case\u2026")
            try:
                next_path, title = self._open_case(case_arg)
            except Exception as e:  # noqa: BLE001
                log.warning("cannot open %s: %s", case_arg, e)
                next_path = self.page + "?" + urllib.parse.urlencode({"error": f"Cannot open {case_arg}: {e}"})

        self.splash.status("Opening the window\u2026")
        geom = self._initial_geometry(webview)
        self.window = webview.create_window(
            title, url=self.server.auth_url(next_path), js_api=br.Bridge(self),
            width=geom["width"], height=geom["height"], x=geom.get("x"), y=geom.get("y"),
            min_size=MIN_SIZE, maximized=bool(geom.get("maximized")), text_select=True, zoomable=True,
            background_color="#0f172a")
        winicon.attach_icon(self.window, icon_path(self.kind))
        ev = self.window.events
        ev.closing += self._on_closing
        ev.resized += self._on_resized
        ev.moved += self._on_moved
        ev.maximized += self._on_maximized
        ev.restored += self._on_restored
        ev.loaded += self._on_loaded
        ev.closed += self._on_main_closed
        self.splash.main_created()
        self.instance.listen(self._on_forward)
        return True

    # ============================================================ cases
    def _open_case(self, path: str) -> tuple[str, str]:
        """Register the case with the server, remember it; returns (url path, window title)."""
        summary = self.server.open_case(path)
        Recent(self.data_dir).add(summary.get("path") or path, summary.get("name"))
        self.initial_case = summary.get("path") or path
        q = urllib.parse.urlencode({"case": summary["id"]})
        return f"{self.page}?{q}", br.window_title(self.kind, summary.get("name"))

    def open_app(self, kind: str, case_path: str | None):
        if kind == self.kind:                      # same app: just navigate
            self._on_forward({"cmd": "open", "path": case_path})
            return
        br.launch_app(kind, case_path, self.data_dir if os.environ.get("ANALYSER_DATA_DIR") else None)

    def set_title(self, title: str | None, window=None):
        w = window or self.window
        if w is not None:
            w.title = br.window_title(self.kind, title)

    def open_window(self, url: str, title: str | None = None) -> bool:
        """Additional window (e.g. an item pop-out) on this app's server; it authenticates like the main one."""
        import webview
        u = (url or "").strip()
        base = self.server.url("")
        if u.startswith(base + "/"):
            u = u[len(base):]
        elif u.startswith(("http://", "https://")):
            import webbrowser
            return bool(webbrowser.open(u))
        if not u.startswith("/") or u.startswith("//"):
            return False
        api = br.Bridge(self)
        w = webview.create_window(br.window_title(self.kind, title), url=self.server.auth_url(u), js_api=api,
                                  width=1200, height=860, min_size=(640, 480), text_select=True, zoomable=True,
                                  background_color="#0f172a")
        api._window = w
        winicon.attach_icon(w, icon_path(self.kind))
        self.popouts.append(w)
        w.events.loaded += lambda: self._inject_guard(w)
        w.events.closed += lambda: self.popouts.remove(w) if w in self.popouts else None
        return True

    def request_exit(self):
        if self.window is not None:
            self.window.destroy()       # -> closing handler (running-job confirmation) -> closed

    def _on_main_closed(self):
        for w in list(self.popouts):
            try:
                w.destroy()
            except Exception:  # noqa: BLE001
                pass

    def _on_forward(self, msg: dict):
        """Message from a second launch (or the other app): open a case and/or come to the front."""
        path = msg.get("path") if isinstance(msg, dict) else None
        if path and self.window is not None and self.kind == "examiner" and self._page_open_case(path):
            path = None                            # the running Examiner page opened it itself
        if path and self.window is not None:
            try:
                url, title = self._open_case(path)
                self.window.load_url(self.server.url(url))
                self.window.title = title
            except Exception as e:  # noqa: BLE001
                log.warning("cannot open forwarded case %s: %s", path, e)
                try:
                    self.window.evaluate_js(f"alert({json.dumps(f'Cannot open {path}: {e}')})")
                except Exception:  # noqa: BLE001
                    pass
        self.bring_to_front()

    def _page_open_case(self, path: str) -> bool:
        """Hand a forwarded case path to the Examiner page (window.caseExaminer.openCase) - keeps the page state."""
        try:
            ok = self.window.evaluate_js(
                "(function(){var c=window.caseExaminer;if(!c||typeof c.openCase!=='function')return false;"
                f"c.openCase({json.dumps(path)});return true;}})()")
        except Exception:  # noqa: BLE001
            return False
        if ok is True:
            try:
                Recent(self.data_dir).add(path)
            except Exception:  # noqa: BLE001
                pass
            return True
        return False

    def bring_to_front(self):
        w = self.window
        if w is None:
            return
        try:
            w.restore()
            w.show()
            hwnd = _hwnd(w)
            if WIN and hwnd:
                u = _user32()
                if u.IsIconic(hwnd):
                    u.ShowWindow(hwnd, 9)          # SW_RESTORE
                u.SetForegroundWindow(hwnd)
            else:
                w.on_top = True
                time.sleep(0.2)
                w.on_top = False
        except Exception:  # noqa: BLE001
            log.debug("bring_to_front failed", exc_info=True)

    # =========================================================== events
    def _on_loaded(self):
        self._inject_guard(self.window)
        self.splash.close()          # the page is on screen: the launch splash has done its job

    @staticmethod
    def _inject_guard(window):
        try:
            window.evaluate_js(LINK_GUARD_JS)
        except Exception:  # noqa: BLE001
            log.debug("link guard injection failed", exc_info=True)

    def _on_closing(self):
        """Runs on the GUI thread; returning False keeps the window open."""
        if self._closing_ok:
            return True
        try:
            jobs = self.server.running_jobs() if self.server else []
        except Exception:  # noqa: BLE001
            log.exception("running_jobs failed")
            jobs = []
        msg = close_warning(self.kind, jobs)
        self._save_geometry()
        if msg and not confirm(self.window, self.title, msg):
            return False
        self._closing_ok = True
        return True

    def _is_maximized(self) -> bool | None:
        hwnd = _hwnd(self.window) if WIN else None
        if hwnd:
            u = _user32()
            return bool(u.IsZoomed(hwnd)) or bool(u.IsIconic(hwnd))
        return None

    def _on_resized(self, width, height):
        m = self._is_maximized()
        if m is None:
            time.sleep(0.05)                     # let a concurrent maximized/restored event land first
            m = self._maximized
        if not m and width >= MIN_SIZE[0] // 2 and height >= MIN_SIZE[1] // 2:
            self._geom.update(width=int(width), height=int(height))

    def _on_moved(self, x, y):
        m = self._is_maximized()
        if m is None:
            time.sleep(0.05)
            m = self._maximized
        if not m and x > -20000 and y > -20000:
            self._geom.update(x=int(x), y=int(y))

    def _on_maximized(self):
        self._maximized = True

    def _on_restored(self):
        self._maximized = False

    def _save_geometry(self):
        try:
            g = {k: self._geom[k] for k in ("x", "y", "width", "height") if isinstance(self._geom.get(k), int)}
            m = self._is_maximized()
            g["maximized"] = bool(self._maximized if m is None else m)
            self.settings.put(g, "windows", self.kind)
        except Exception:  # noqa: BLE001
            log.debug("saving geometry failed", exc_info=True)

    def _initial_geometry(self, webview) -> dict:
        try:
            screens = [(s.x, s.y, s.width, s.height) for s in (webview.screens or [])]
        except Exception:  # noqa: BLE001
            screens = []
        return fit_geometry(self._geom, screens)


# ======================================================================
# helpers (GUI-free parts are unit-tested)
# ======================================================================
def fit_geometry(saved: dict, screens: list[tuple[int, int, int, int]]) -> dict:
    """Saved window geometry made safe for the current monitors: default 1440x900 (shrunk to the screen), a
    position only if the title bar would be visible on some screen."""
    w = saved.get("width") if isinstance(saved.get("width"), int) else DEFAULT_SIZE[0]
    h = saved.get("height") if isinstance(saved.get("height"), int) else DEFAULT_SIZE[1]
    w, h = max(w, MIN_SIZE[0]), max(h, MIN_SIZE[1])
    out = {"width": w, "height": h, "maximized": bool(saved.get("maximized"))}
    if screens:
        primary = screens[0]
        out["width"] = min(w, max(MIN_SIZE[0], primary[2] - 40))
        out["height"] = min(h, max(MIN_SIZE[1], primary[3] - 60))
    x, y = saved.get("x"), saved.get("y")
    if isinstance(x, int) and isinstance(y, int) and screens:
        for sx, sy, sw, sh in screens:
            # top strip of the window (title bar) must be on this screen
            if sx - 50 <= x <= sx + sw - 200 and sy - 10 <= y <= sy + sh - 100:
                out["x"], out["y"] = x, y
                break
    return out


def close_warning(kind: str, jobs: list[dict]) -> str | None:
    """Text of the close confirmation, or None when the window can close silently."""
    detached = [j for j in jobs if j.get("detached")]
    inproc = [j for j in jobs if not j.get("detached")]
    if kind == "examiner" and not inproc:
        return None
    if not detached and not inproc:
        return None
    lines = []
    if detached:
        lines.append(f"{len(detached)} processing job(s) are still running:")
        lines += [f"   \u2022 {j['case_name']} \u2014 job {j['job_id']}" for j in detached[:8]]
        lines.append("")
        lines.append("Processing continues in the background after this window closes. "
                     "Reopen MIRA Process at any time to follow its progress.")
    if inproc:
        if lines:
            lines.append("")
        kinds = ", ".join(sorted({j["kind"] for j in inproc}))
        lines.append(f"{len(inproc)} task(s) running inside this window ({kinds}) will be interrupted.")
    lines.append("")
    lines.append("Close anyway?")
    return "\n".join(lines)


_U32 = None


def _user32():
    """user32 with explicit prototypes (HWND is pointer-sized on 64-bit Windows)."""
    global _U32
    if _U32 is None:
        import ctypes
        from ctypes import wintypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.MessageBoxW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.UINT]
        u.MessageBoxW.restype = ctypes.c_int
        for name in ("IsZoomed", "IsIconic", "SetForegroundWindow"):
            getattr(u, name).argtypes = [wintypes.HWND]
            getattr(u, name).restype = wintypes.BOOL
        u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        u.ShowWindow.restype = wintypes.BOOL
        _U32 = u
    return _U32


def _hwnd(window) -> int | None:
    if not WIN or window is None:
        return None
    try:
        h = window.native.Handle
        return int(h.ToInt64()) if hasattr(h, "ToInt64") else int(h)
    except Exception:  # noqa: BLE001
        return None


def confirm(window, title: str, message: str) -> bool:
    """Yes/No question from the GUI thread (pywebview's own dialog would deadlock inside `closing`)."""
    if WIN:
        MB_YESNO, MB_ICONWARNING, MB_DEFBUTTON2, IDYES = 0x4, 0x30, 0x100, 6
        return _user32().MessageBoxW(_hwnd(window), message, title,
                                                MB_YESNO | MB_ICONWARNING | MB_DEFBUTTON2) == IDYES
    try:
        from qtpy.QtWidgets import QApplication, QMessageBox
        if QApplication.instance() is not None:
            r = QMessageBox.question(None, title, message, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                     QMessageBox.StandardButton.No)
            return r == QMessageBox.StandardButton.Yes
    except Exception:  # noqa: BLE001
        pass
    log.warning("closing with running jobs (no dialog available): %s", message)
    return True


def message_box(title: str, message: str):
    """Last-resort error message (no window, no console)."""
    log.error("%s: %s", title, message)
    if WIN:
        try:
            _user32().MessageBoxW(None, message, title, 0x10 | 0x10000)   # MB_ICONERROR | MB_SETFOREGROUND
            return
        except Exception:  # noqa: BLE001
            pass
    if sys.stderr is not None:
        try:
            print(f"{title}: {message}", file=sys.stderr)
        except Exception:  # noqa: BLE001
            pass


def main(kind: str, argv: list[str] | None = None) -> int:
    winicon.set_app_id(kind)        # Windows: own taskbar identity (not "Python") - before any window exists
    return Shell(kind).run(sys.argv[1:] if argv is None else argv)
