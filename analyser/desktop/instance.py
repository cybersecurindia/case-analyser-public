"""Single instance per application + forwarding of "open this case" to the running instance.

* Lock: a named mutex ``Local\\CaseAnalyser.<app>`` on Windows (per logon session, released by the OS when the
  process dies), ``fcntl.flock`` on ``<data>/run/<app>.lock`` elsewhere.
* Channel: the running instance listens on ``127.0.0.1:<random>`` and publishes ``{pid, port, token}`` in
  ``<data>/run/<app>.json`` (per-user folder). A second launch connects, sends one JSON line
  ``{"token": ..., "cmd": "open", "path": ...}`` and exits after the answer ``ok``.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import socket
import threading
import time
from typing import Callable

from analyser import runtime

log = logging.getLogger("analyser.desktop")
WIN = os.name == "nt"
ERROR_ALREADY_EXISTS = 183


def run_dir(data_dir: str | None = None) -> str:
    d = os.path.join(data_dir or runtime.data_dir(), "run")
    os.makedirs(d, exist_ok=True)
    return d


class SingleInstance:
    def __init__(self, kind: str, data_dir: str | None = None):
        self.kind = kind
        self.dir = run_dir(data_dir)
        self.info_path = os.path.join(self.dir, f"{kind}.json")
        self.token = secrets.token_hex(16)
        self.on_message: Callable[[dict], object] | None = None
        self._lock = None
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    # ------------------------------------------------------------------ lock
    def acquire(self) -> bool:
        """True if this process is now THE instance of the app."""
        if WIN:
            import ctypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.CreateMutexW.restype = ctypes.c_void_p
            h = k32.CreateMutexW(None, False, f"Local\\CaseAnalyser.{self.kind}")
            err = ctypes.get_last_error()
            if not h:
                return True   # cannot tell - behave as the only instance
            if err == ERROR_ALREADY_EXISTS:
                k32.CloseHandle(ctypes.c_void_p(h))
                return False
            self._lock = h
            return True
        import fcntl
        f = open(os.path.join(self.dir, f"{self.kind}.lock"), "a+")
        try:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self._lock = f
        return True

    def release(self):
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        try:
            with open(self.info_path, encoding="utf-8") as f:
                if json.load(f).get("token") == self.token:
                    os.remove(self.info_path)
        except (OSError, ValueError):
            pass
        if self._lock is not None:
            if WIN:
                import ctypes
                ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(self._lock))
            else:
                try:
                    self._lock.close()
                except OSError:
                    pass
            self._lock = None

    # -------------------------------------------------------------- listener
    def listen(self, handler: Callable[[dict], object] | None = None) -> int:
        """Start accepting forwarded messages; returns the port."""
        if handler is not None:
            self.on_message = handler
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(("127.0.0.1", 0))
        s.listen(8)
        s.settimeout(0.5)
        self._sock = s
        port = s.getsockname()[1]
        tmp = self.info_path + f".{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"pid": os.getpid(), "port": port, "token": self.token, "app": self.kind}, f)
        os.replace(tmp, self.info_path)
        self._thread = threading.Thread(target=self._loop, name=f"{self.kind}-instance", daemon=True)
        self._thread.start()
        return port

    def _loop(self):
        while not self._stop.is_set():
            s = self._sock
            if s is None:
                return
            try:
                conn, _ = s.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn: socket.socket):
        with conn:
            try:
                conn.settimeout(5)
                buf = b""
                while b"\n" not in buf and len(buf) < 65536:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buf += chunk
                msg = json.loads(buf.decode("utf-8").strip() or "{}")
                if not isinstance(msg, dict) or msg.get("token") != self.token:
                    conn.sendall(b"denied\n")
                    return
                msg.pop("token", None)
                conn.sendall(b"ok\n")
            except (OSError, ValueError):
                return
        handler = self.on_message
        if handler is not None:
            try:
                handler(msg)
            except Exception:  # noqa: BLE001
                log.exception("forwarded message failed: %r", msg)


def read_info(kind: str, data_dir: str | None = None) -> dict | None:
    try:
        with open(os.path.join(run_dir(data_dir), f"{kind}.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) and d.get("port") and d.get("token") else None
    except (OSError, ValueError):
        return None


def _allow_foreground(pid):
    if WIN and pid:
        try:
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(int(pid))
        except Exception:  # noqa: BLE001
            pass


def send(kind: str, msg: dict, timeout: float = 0.0, data_dir: str | None = None) -> bool:
    """Deliver msg to the running instance of `kind`. Retries until `timeout` (seconds) when the instance is
    still starting. Returns True when the instance acknowledged it."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        info = read_info(kind, data_dir)
        if info:
            _allow_foreground(info.get("pid"))
            try:
                with socket.create_connection(("127.0.0.1", int(info["port"])), timeout=3) as c:
                    c.sendall((json.dumps({**msg, "token": info["token"]}) + "\n").encode("utf-8"))
                    c.settimeout(5)
                    if c.recv(16).startswith(b"ok"):
                        return True
            except (OSError, ValueError):
                pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


def is_running(kind: str, data_dir: str | None = None) -> bool:
    """True if an instance of `kind` holds the lock (cheap check, no message sent)."""
    probe = SingleInstance(kind, data_dir)
    if probe.acquire():
        probe.release()
        return False
    return True
