"""Run a definition against one file in a separate process with a wall-clock timeout.

Used by the live test and the re-run / ingest-finalise job, so a pathological regex, a slow query or a plugin
that never returns cannot hang the server: on timeout the child process is killed and a fresh one started.
(Python plugins therefore run in a worker process, never in the server's own process.)
"""
from __future__ import annotations

import concurrent.futures as cf
import multiprocessing
import threading

DEFAULT_TIMEOUT = 120.0


def _child(defn: dict, path: str, info: dict, preview, force: bool) -> dict:
    from .engine import parse_file
    return parse_file(defn, path, info, preview=preview, force=force)


class Sandbox:
    def __init__(self):
        self._ex: cf.ProcessPoolExecutor | None = None
        self._lock = threading.Lock()

    def _pool(self) -> cf.ProcessPoolExecutor:
        if self._ex is None:
            self._ex = cf.ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"))
        return self._ex

    def _kill(self):
        ex, self._ex = self._ex, None
        if ex is None:
            return
        for p in list(getattr(ex, "_processes", {}).values()):
            try:
                p.kill()
            except Exception:  # noqa: BLE001
                pass
        try:
            ex.shutdown(wait=False, cancel_futures=True)
        except Exception:  # noqa: BLE001
            pass

    def run(self, defn: dict, path: str, info: dict, preview=None, force: bool = False,
            timeout: float = DEFAULT_TIMEOUT) -> dict:
        with self._lock:
            for attempt in (1, 2):
                try:
                    fut = self._pool().submit(_child, defn, path, info, preview, force)
                except Exception:  # noqa: BLE001 - broken pool: rebuild once
                    self._kill()
                    if attempt == 2:
                        raise
                    continue
                try:
                    return fut.result(timeout=timeout)
                except cf.TimeoutError:
                    self._kill()
                    return {"matched": True, "reasons": [], "outputs": [], "timeout": True,
                            "errors": [f"Timed out after {timeout:g} s: parsing stopped (child process killed)"]}
                except cf.process.BrokenProcessPool:
                    self._kill()
                    return {"matched": True, "reasons": [], "outputs": [],
                            "errors": ["The parser process crashed on this file"]}
                except Exception as e:  # noqa: BLE001 - exception raised inside the child
                    return {"matched": True, "reasons": [], "outputs": [],
                            "errors": [f"{type(e).__name__}: {str(e)[:500]}"]}
        return {"matched": False, "reasons": [], "outputs": [], "errors": ["sandbox unavailable"]}

    def close(self):
        with self._lock:
            ex, self._ex = self._ex, None
        if ex is not None:
            ex.shutdown(wait=False, cancel_futures=True)


_shared: Sandbox | None = None


def shared() -> Sandbox:
    global _shared
    if _shared is None:
        _shared = Sandbox()
    return _shared
