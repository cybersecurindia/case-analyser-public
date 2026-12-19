"""Launch splash of Arcanix MIRA Process / MIRA Examine (artwork: packaging/branding, tools/branding/make_branding.py).

Two layers, both strictly optional - if anything here fails the application starts exactly as without a splash:

* Frozen builds: the PyInstaller bootloader shows ``splash-<app>.png`` (``Splash()`` in packaging/case_analyser.spec)
  the moment the .exe starts, while Python and the engine load. ``pyi_*`` below update its status text and close it.
* Every run (frozen or from source): a small frameless pywebview window with the same artwork, a status line and an
  indeterminate progress bar is shown while the local engine starts and the main window loads its page; it is closed
  when the main window has loaded (or after ``MAX_SECONDS`` at the latest). In frozen builds it takes over from the
  bootloader splash seamlessly (same image, same place).

Switch off with the environment variable ``CA_NO_SPLASH=1`` (e.g. for automated UI tests or remote sessions).
"""
from __future__ import annotations

import base64
import html
import json
import logging
import os
import threading

from analyser import runtime

log = logging.getLogger("analyser.desktop")

WIDTH, HEIGHT = 600, 440
MAX_SECONDS = 45.0          # safety net: the splash never outlives a stuck start-up by more than this
APPS = {
    "processor": {"name": "process", "label": "Process", "accent": "#2DD4BF"},
    "examiner": {"name": "examine", "label": "Examine", "accent": "#F5B83D"},
}


def enabled() -> bool:
    return os.environ.get("CA_NO_SPLASH", "").strip().lower() not in ("1", "true", "yes", "on")


# ------------------------------------------------------------------ PyInstaller bootloader splash
def _pyi():
    """The pyi_splash module of a frozen build with a splash screen, else None (never raises)."""
    if not runtime.is_frozen():
        return None
    try:
        import pyi_splash  # type: ignore[import-not-found]  # provided by the PyInstaller bootloader only
        return pyi_splash if pyi_splash.is_alive() else None
    except Exception:  # noqa: BLE001
        return None


def pyi_status(text: str) -> None:
    s = _pyi()
    if s is not None:
        try:
            s.update_text(text)
        except Exception:  # noqa: BLE001
            pass


def pyi_close() -> None:
    s = _pyi()
    if s is not None:
        try:
            s.close()
        except Exception:  # noqa: BLE001
            pass


# ------------------------------------------------------------------ artwork
def image_path(kind: str, hidpi: bool = True) -> str | None:
    name = APPS[kind]["name"]
    for fn in ((f"splash-{name}@2x.png",) if hidpi else ()) + (f"splash-{name}.png",):
        p = runtime.resource("branding", fn) or runtime.resource("packaging", "branding", fn)
        if p:
            return p
    return None


def html_page(kind: str, version: str = "", status: str = "Starting\u2026") -> str:
    """Self-contained splash page (artwork inlined as a data URI; a plain CSS fallback when the PNG is missing)."""
    app = APPS[kind]
    bg = ""
    p = image_path(kind)
    if p:
        try:
            with open(p, "rb") as f:
                bg = "url(data:image/png;base64," + base64.b64encode(f.read()).decode("ascii") + ")"
        except OSError:
            bg = ""
    fallback = "" if bg else (
        "<div class='fb'><div class='fb-co'>ARCANIX</div><div class='fb-mira'>MIRA</div>"
        "<div class='fb-full'>Multi-source Investigation &amp; Review Analyzer</div>"
        f"<div class='fb-app'>{html.escape(app['label'])}</div><div class='fb-foot'>\u00a9 Arcanix</div></div>")
    ver = f"Version {html.escape(version)}" if version else ""
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Arcanix MIRA {html.escape(app['label'])}</title>
<style>
html,body{{margin:0;width:100%;height:100%;overflow:hidden;background:#0d0b1c;cursor:progress;user-select:none}}
.s{{position:fixed;inset:0;background:{bg or 'linear-gradient(135deg,#1E1A4A,#07070E)'} center/100% 100% no-repeat;
  font:12px/1.3 'Segoe UI',system-ui,sans-serif;color:#9AA0B8}}
.st{{position:absolute;left:48px;right:48px;top:356px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:#C9CCE0}}
.bar{{position:absolute;left:48px;right:48px;top:378px;height:2px;background:rgba(255,255,255,.10);overflow:hidden;border-radius:2px}}
.bar i{{position:absolute;top:0;bottom:0;width:28%;background:{app['accent']};border-radius:2px;animation:run 1.4s cubic-bezier(.45,0,.4,1) infinite}}
@keyframes run{{0%{{left:-28%}}100%{{left:100%}}}}
@media (prefers-reduced-motion:reduce){{.bar i{{animation:none;left:0;width:100%;opacity:.5}}}}
.v{{position:absolute;right:48px;bottom:24px;font-size:11.5px}}
.fb{{position:absolute;left:48px;top:44px;color:#F4F5FA;font-family:'Segoe UI',system-ui,sans-serif}}
.fb-co{{letter-spacing:.3em;font-weight:700;color:#C9CCE0}}.fb-mira{{font-size:88px;font-weight:800;line-height:1.1}}.fb-full{{font-weight:600;color:#C9CCE0;margin:-4px 0 8px}}
.fb-app{{font-size:36px;font-weight:700;margin-top:60px}}.fb-foot{{position:fixed;left:48px;bottom:24px;font-size:12px;color:#9AA0B8}}
</style></head><body><div class="s" role="progressbar" aria-label="Starting Arcanix MIRA {html.escape(app['label'])}">{fallback}
<div class="st" id="st">{html.escape(status)}</div><div class="bar"><i></i></div><div class="v">{ver}</div></div>
<script>window.setStatus=function(t){{var e=document.getElementById('st');if(e)e.textContent=t;}};</script>
</body></html>"""


# ------------------------------------------------------------------ pywebview splash window
class Splash:
    """Frameless, centred splash window. All methods are no-ops after a failure or once closed."""

    def __init__(self, kind: str):
        self.kind = kind
        self.window = None
        self._closed = threading.Event()
        self._main = threading.Event()
        self._timer: threading.Timer | None = None

    def create(self, webview, version: str = "") -> bool:
        """Create the window (call before webview.start()). False if no splash is shown."""
        if not enabled():
            return False
        try:
            self.window = webview.create_window(
                f"Arcanix MIRA {APPS[self.kind]['label']}", html=html_page(self.kind, version),
                width=WIDTH, height=HEIGHT, resizable=False, frameless=True, easy_drag=False, on_top=True,
                focus=False, background_color="#0d0b1c", text_select=False)
            # hand over from the bootloader splash once ours is on screen (same artwork, same place)
            self.window.events.shown += pyi_close
            try:                    # Windows taskbar button of the splash: the app icon, not Python's
                from .common import icon_path
                from .winicon import attach_icon
                attach_icon(self.window, icon_path(self.kind))
            except Exception:  # noqa: BLE001
                log.debug("splash icon not attached", exc_info=True)
            self.window.events.loaded += pyi_close
        except Exception:  # noqa: BLE001
            log.debug("splash window not available", exc_info=True)
            self.window = None
            return False
        self._arm(MAX_SECONDS)
        return True

    def _arm(self, seconds: float) -> None:
        self._timer = threading.Timer(seconds, self._timeout)
        self._timer.daemon = True
        self._timer.start()

    def _timeout(self) -> None:
        # Only close once the main window exists: closing the last window would end the GUI loop (and the app).
        if self._main.is_set():
            self.close()
        elif not self._closed.is_set():
            self._arm(5.0)

    def main_created(self) -> None:
        """The main window exists (from now on the splash may close without ending the GUI loop)."""
        self._main.set()

    @property
    def active(self) -> bool:
        return self.window is not None and not self._closed.is_set()

    def status(self, text: str) -> None:
        pyi_status(text)
        if not self.active:
            return
        try:
            self.window.evaluate_js(f"window.setStatus && window.setStatus({json.dumps(text)})")
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        pyi_close()
        if self._closed.is_set():
            return
        self._closed.set()
        if self._timer is not None:
            self._timer.cancel()
        w, self.window = self.window, None
        if w is not None:
            try:
                w.destroy()
            except Exception:  # noqa: BLE001
                log.debug("closing the splash failed", exc_info=True)
