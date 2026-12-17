"""`CaseProcessor.exe --demo-data [DIR]` (Start-menu shortcut "Generate demo data"): writes the fictional
"Operation Silver Harbour" dataset (demo/make_demo_data.py) with a small progress window, then shows the folder."""
from __future__ import annotations

import html
import logging
import os
import threading

from .bridge import reveal
from .common import setup_logging

log = logging.getLogger("analyser.desktop")

PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><style>
body{{font-family:'Segoe UI',Roboto,Arial,sans-serif;background:#0f172a;color:#e2e8f0;margin:0;padding:28px;
user-select:text}}h2{{margin:0 0 12px;font-weight:600}}p{{color:#cbd5e1;line-height:1.45}}code{{background:#1e293b;
padding:2px 6px;border-radius:4px;word-break:break-all}}.bar{{height:6px;background:#1e293b;border-radius:3px;
overflow:hidden;margin:18px 0}}.bar i{{display:block;height:100%;width:40%;background:#338ced;animation:m 1.4s infinite
ease-in-out}}@keyframes m{{0%{{margin-left:-40%}}100%{{margin-left:100%}}}}button{{background:#338ced;color:#fff;border:0;
padding:8px 16px;border-radius:6px;font-size:14px;margin-right:8px;cursor:pointer}}button.alt{{background:#334155}}
</style></head><body>{body}</body></html>"""


class _Api:
    def __init__(self, out_dir):
        self._out = out_dir
        self._window = None

    def open_folder(self):
        reveal(self._out)

    def close(self):
        if self._window is not None:
            self._window.destroy()


def _body_working(out_dir):
    return (f"<h2>Generating demo data&hellip;</h2><p>Operation Silver Harbour (fictional) &mdash; about 240 files.</p>"
            f"<div class='bar'><i></i></div><p>Folder: <code>{html.escape(out_dir)}</code></p>")


def _body_done(out_dir, stats):
    return (f"<h2>Demo data ready</h2><p>{stats.get('files', 0)} files ({stats.get('bytes', 0) / 1e6:.1f} MB) in "
            f"<code>{html.escape(out_dir)}</code></p><p>In Case Processor: create a case, then add each folder in "
            f"it as evidence. Password of the encrypted archive: <code>Harbour2024!</code></p>"
            f"<button onclick='pywebview.api.open_folder()'>Show folder</button>"
            f"<button class='alt' onclick='pywebview.api.close()'>Close</button>")


def _body_error(err):
    return (f"<h2>Demo data could not be generated</h2><p><code>{html.escape(err)}</code></p>"
            f"<button class='alt' onclick='pywebview.api.close()'>Close</button>")


def generate(out_dir: str) -> dict:
    from demo.make_demo_data import generate as gen
    return gen(os.path.abspath(out_dir))


def run_demo(out_dir: str, gui: str | None = None) -> int:
    setup_logging("demo")
    out_dir = os.path.abspath(out_dir)
    result: dict = {}
    closed = threading.Event()

    def show(window, body):
        if window is not None and not closed.is_set():
            try:
                window.load_html(PAGE.format(body=body))
            except Exception:  # noqa: BLE001
                pass

    def work(window=None):
        try:
            result["stats"] = generate(out_dir)
            log.info("demo data written to %s", out_dir)
            show(window, _body_done(out_dir, result["stats"]))
        except Exception as e:  # noqa: BLE001
            log.exception("demo data generation failed")
            result["error"] = f"{type(e).__name__}: {e}"
            show(window, _body_error(result["error"]))

    try:
        import webview
        api = _Api(out_dir)
        win = webview.create_window("Case Analyser \u2014 demo data", html=PAGE.format(body=_body_working(out_dir)),
                                    js_api=api, width=600, height=330, resizable=False, background_color="#0f172a",
                                    text_select=True)
        api._window = win
        win.events.closed += closed.set
        worker = threading.Thread(target=work, args=(win,), name="demo-data", daemon=True)
        webview.start(func=worker.start, gui=gui or None)
        if worker.is_alive():          # window closed early: finish writing the dataset anyway
            worker.join()
    except Exception:  # noqa: BLE001 - no GUI available: run headless
        log.debug("demo window unavailable", exc_info=True)
        if not result:
            work(None)
            if "stats" in result:
                print(f"Demo data written to {out_dir}")
            else:
                print(f"Demo data failed: {result.get('error')}")
    return 0 if "stats" in result else 1
