"""The worker process a plugin runs in (started by analyser.plugins.host with the multiprocessing "spawn" method).

Before any plugin code is imported the worker
  * drops the parent's environment variables (keeps only what Python needs) and points TEMP at the run's scratch
    folder;
  * sets resource limits where the OS allows (POSIX: address-space limit = limits.memory_mb; Windows has none);
  * installs a PEP 578 audit hook that refuses: socket creation / connection / name lookups and the stdlib network
    clients (no network, ever); starting processes (subprocess, os.system, exec, spawn, fork); ctypes (foreign
    memory / native calls); writing, renaming or deleting files anywhere except the scratch folder; reading
    files or listing folders under the case folder, the workspace, the application data folder and the evidence
    source folders (the plugin's own package folder excepted); SQLite databases outside the scratch folder.

Evidence is reached ONLY through the RPC context below (``ctx.open`` returns a read-only stream whose bytes come from
the parent; no file-system path to the case store is ever handed to the plugin).

LIMITATION (stated in the SDK documentation): Python cannot be fully sandboxed in-process. Audit hooks are a
best-effort guard, not a security boundary; code that is malicious from the start can find ways around them. The
worker process, the time limit and the validation of every result protect the case and the ingest from BUGGY
plugins; protection from MALICIOUS plugins rests on installing only trusted code (shown permissions, recorded hash).

Wire protocol (multiprocessing Connection, bytes frames): every frame from the worker is UTF-8 JSON (the parent
never unpickles anything a plugin could influence). Frames from the parent are JSON, except the reply to a ``read``
request: one raw frame, ``b"\\x00" + data`` or ``b"\\x01" + JSON error``.
"""
from __future__ import annotations

import importlib
import io
import json
import os
import sys
import traceback

MAX_FRAME = 64 * 1024 * 1024
READ_CHUNK = 4 * 1024 * 1024

_NET_EVENTS = {
    "socket.__new__", "socket.connect", "socket.bind", "socket.getaddrinfo", "socket.gethostbyname",
    "socket.gethostbyname_ex", "socket.gethostbyaddr", "socket.getnameinfo", "socket.sendto", "socket.sendmsg",
    "socket.sethostname", "urllib.Request", "http.client.connect", "http.client.send", "ftplib.connect",
    "smtplib.connect", "telnetlib.Telnet.open", "nntplib.connect", "poplib.connect", "imaplib.open",
    "webbrowser.open",
}
_PROC_EVENTS = {
    "subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork", "os.forkpty",
    "os.startfile", "os.kill", "os.killpg", "pty.spawn", "_winapi.CreateProcess", "os.add_dll_directory",
    "msvcrt.open_osfhandle",
}
_WRITE_PATH_EVENTS = {   # event -> indexes of path arguments that must lie inside the scratch folder
    "os.remove": (0,), "os.rmdir": (0,), "os.mkdir": (0,), "os.rename": (0, 1), "os.chmod": (0,), "os.chown": (0,),
    "os.truncate": (0,), "os.utime": (0,), "shutil.rmtree": (0,), "shutil.copyfile": (1,), "shutil.copytree": (1,),
    "shutil.move": (0, 1), "shutil.chown": (0,), "os.chflags": (0,), "os.lchflags": (0,), "os.setxattr": (0,),
    "os.removexattr": (0,),
}
_DENY_ALWAYS = {"os.symlink", "os.link", "os.mkfifo", "os.mknod"}
_READ_LIST_EVENTS = {"os.listdir": 0, "os.scandir": 0, "glob.glob": 0, "os.walk": 0}
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC


class _Guard:
    def __init__(self, temp_dir: str, allow_read: list[str], deny: list[str]):
        self.temp = self._norm(temp_dir)
        self.allow = [self._norm(p) for p in allow_read if p]
        self.deny = [self._norm(p) for p in deny if p]
        self.busy = False

    @staticmethod
    def _norm(p) -> str:
        if isinstance(p, bytes):
            p = os.fsdecode(p)
        p = os.fspath(p)
        try:
            p = os.path.realpath(p)
        except (OSError, ValueError):
            p = os.path.abspath(p)
        return os.path.normcase(p)

    @staticmethod
    def _under(p: str, root: str) -> bool:
        return p == root or p.startswith(root.rstrip(os.sep) + os.sep)

    def _path(self, v) -> str | None:
        if v is None or isinstance(v, int):
            return None
        try:
            return self._norm(v)
        except TypeError:
            return None

    def check_write(self, v, what: str):
        p = self._path(v)
        if p is not None and not self._under(p, self.temp):
            raise PermissionError(f"plugins may only {what} files inside ctx.temp_dir")

    def check_read(self, v):
        p = self._path(v)
        if p is None:
            return
        if self._under(p, self.temp) or any(self._under(p, a) for a in self.allow):
            return
        if any(self._under(p, d) for d in self.deny):
            raise PermissionError("plugins cannot read the case / evidence folders directly - use ctx.open(item_id)")

    def __call__(self, event: str, args):
        if self.busy:
            return
        if event in _NET_EVENTS:
            raise PermissionError(f"network access is blocked for plugins ({event})")
        if event in _PROC_EVENTS:
            raise PermissionError(f"starting or signalling processes is blocked for plugins ({event})")
        if event.startswith("ctypes.") or event in _DENY_ALWAYS:
            raise PermissionError(f"{event} is blocked for plugins")
        if event not in ("open", "sqlite3.connect", "sqlite3.connect/handle") and event not in _WRITE_PATH_EVENTS \
                and event not in _READ_LIST_EVENTS:
            return
        self.busy = True
        try:
            if event == "open":
                path, mode, flags = (list(args) + [None, None, None])[:3]
                write = (isinstance(mode, str) and any(c in mode for c in "wax+")) or \
                        (isinstance(flags, int) and bool(flags & _WRITE_FLAGS))
                if write:
                    self.check_write(path, "write")
                else:
                    self.check_read(path)
            elif event == "sqlite3.connect":
                db = args[0] if args else None
                if isinstance(db, (str, bytes, os.PathLike)):
                    s = os.fsdecode(os.fspath(db))
                    if s in ("", ":memory:") or s.startswith("file::memory:"):
                        return
                    if s.startswith("file:"):
                        s = s[5:].split("?", 1)[0]
                    self.check_write(s, "open SQLite databases (copy the item with api.copy_to_temp first) or create")
            elif event in _WRITE_PATH_EVENTS:
                for i in _WRITE_PATH_EVENTS[event]:
                    if i < len(args):
                        self.check_write(args[i], "change")
            elif event in _READ_LIST_EVENTS:
                i = _READ_LIST_EVENTS[event]
                if i < len(args):
                    self.check_read(args[i])
        finally:
            self.busy = False


def _limits(memory_mb: int):
    try:
        import resource
    except ImportError:          # Windows: no rlimits (documented)
        return {"memory": "not enforced on this OS"}
    out = {}
    lim = int(memory_mb) * 1024 * 1024
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        if hard != resource.RLIM_INFINITY:
            lim = min(lim, hard)
        resource.setrlimit(resource.RLIMIT_AS, (lim, hard))
        out["memory"] = f"{lim // (1024 * 1024)} MB address space"
    except (ValueError, OSError, AttributeError):
        out["memory"] = "could not be set"
    try:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    except (ValueError, OSError, AttributeError):
        pass
    return out


def _clean_env(temp_dir: str):
    keep = {"PATH", "SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC", "LANG", "LC_ALL", "PYTHONHASHSEED"}
    for k in list(os.environ):
        if k not in keep:
            del os.environ[k]
    for k in ("TMP", "TEMP", "TMPDIR"):
        os.environ[k] = temp_dir
    os.environ["HOME"] = temp_dir
    import tempfile
    tempfile.tempdir = temp_dir


# ----------------------------------------------------------------------------------------- RPC client
class _Channel:
    def __init__(self, conn):
        self.conn = conn

    def send(self, obj: dict):
        self.conn.send_bytes(json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8"))

    def recv(self) -> dict:
        return json.loads(self.conn.recv_bytes().decode("utf-8"))

    def rpc(self, method: str, **args):
        from . import api
        self.send({"op": "rpc", "method": method, "args": args})
        r = self.recv()
        if r.get("ok"):
            return r.get("value")
        if r.get("permission"):
            raise api.PermissionDenied(r.get("error") or "permission denied")
        raise api.PluginError(r.get("error") or "request failed")

    def read(self, handle: int, offset: int, n: int) -> bytes:
        from . import api
        self.send({"op": "rpc", "method": "read", "args": {"handle": handle, "offset": offset, "n": n}})
        b = self.conn.recv_bytes()
        if b[:1] == b"\x00":
            return b[1:]
        raise api.PluginError(json.loads(b[1:].decode("utf-8")).get("error") or "read failed")


class RemoteRaw(io.RawIOBase):
    """Read-only, seekable view of an item's bytes served by the parent."""

    def __init__(self, ch: _Channel, handle: int, size: int, name: str = ""):
        super().__init__()
        self._ch, self._h, self._size, self._pos, self.name = ch, handle, int(size), 0, name

    def readable(self):
        return True

    def seekable(self):
        return True

    def writable(self):
        return False

    def tell(self):
        return self._pos

    def seek(self, offset, whence=io.SEEK_SET):
        if whence == io.SEEK_SET:
            pos = offset
        elif whence == io.SEEK_CUR:
            pos = self._pos + offset
        elif whence == io.SEEK_END:
            pos = self._size + offset
        else:
            raise ValueError("invalid whence")
        if pos < 0:
            raise ValueError("negative seek position")
        self._pos = pos
        return pos

    def readinto(self, b):
        if self.closed:
            raise ValueError("I/O operation on closed stream")
        n = min(len(b), READ_CHUNK, max(0, self._size - self._pos))
        if n <= 0:
            return 0
        data = self._ch.read(self._h, self._pos, n)
        b[:len(data)] = data
        self._pos += len(data)
        return len(data)

    def size(self) -> int:
        return self._size

    def close(self):
        if not self.closed:
            try:
                self._ch.rpc("close", handle=self._h)
            except Exception:  # noqa: BLE001
                pass
        super().close()


def _stream(ch, handle, size, name):
    return io.BufferedReader(RemoteRaw(ch, handle, size, name), buffer_size=1024 * 1024)


class Context:
    """``ctx`` handed to plugin code (see analyser.plugins.api for the documented surface)."""

    def __init__(self, ch: _Channel, spec: dict):
        self._ch = ch
        self.plugin = dict(spec["plugin"])
        self.params = dict(spec.get("params") or {})
        self.case = dict(spec.get("case") or {})
        self.temp_dir = spec["temp_dir"]
        self.permissions = tuple(spec.get("permissions") or ())

    def _need(self, perm):
        from . import api
        if perm not in self.permissions:
            raise api.PermissionDenied(f"this plugin did not declare the '{perm}' permission in plugin.json")

    def log(self, message) -> None:
        self._ch.rpc("log", message=str(message)[:2000])

    def progress(self, done, total=None, message=None) -> None:
        self._ch.rpc("progress", done=int(done), total=None if total is None else int(total),
                     message=None if message is None else str(message)[:300])

    def _paged(self, method, limit, **filters):
        self._need("read_artifacts" if method in ("artifacts", "comms") else "read_items")
        after, left = 0, limit
        while True:
            page = self._ch.rpc(method, after_id=after, limit=500 if left is None else min(500, left), **filters)
            for row in page:
                yield row
            if left is not None:
                left -= len(page)
                if left <= 0:
                    return
            if len(page) < 500:
                return
            after = page[-1]["id"]

    def items(self, category=None, ext=None, mime=None, name_like=None, ids=None, limit=None):
        return self._paged("items", limit, category=category, ext=ext, mime=mime, name_like=name_like,
                           ids=list(ids) if ids is not None else None)

    def item(self, item_id):
        self._need("read_items")
        return self._ch.rpc("item", item_id=int(item_id))

    def open(self, item_id):
        self._need("read_items")
        r = self._ch.rpc("open", item_id=int(item_id))
        return _stream(self._ch, r["handle"], r["size"], r.get("name") or "")

    def artifacts(self, type=None, item_id=None, limit=None):  # noqa: A002
        return self._paged("artifacts", limit, type=type, item_id=item_id)

    def comms(self, channel=None, limit=None):
        return self._paged("comms", limit, channel=channel)

    def add_artifact(self, item_id, artifact: dict) -> None:
        self._need("write_artifacts")
        from . import api
        self._ch.rpc("add_artifact", item_id=int(item_id), artifact=api._plain(artifact))

    def add_tag(self, item_id, tag: str, note: str | None = None) -> None:
        self._need("write_tags")
        self._ch.rpc("add_tag", item_id=int(item_id), tag=str(tag), note=None if note is None else str(note))


# ----------------------------------------------------------------------------------------- main
def _result_json(kind: str, value):
    from . import api
    if value is None:
        return None
    if isinstance(value, api.Result):
        value = value.to_dict()
    if not isinstance(value, dict):
        raise api.PluginError(f"{api.ENTRY_POINTS[kind]}() must return "
                              f"{'api.Result' if kind in ('parser', 'enricher') else 'a dict'} or None, "
                              f"not {type(value).__name__}")
    return api._plain(value)


def main(conn, spec: dict):
    ch = _Channel(conn)
    try:
        _clean_env(spec["temp_dir"])
        limits = _limits(spec.get("memory_mb") or 1024)
        sys.dont_write_bytecode = True
        from . import api  # noqa: F401  (import product modules BEFORE the guard and the plugin)
        import analyser.extract.parsers  # noqa: F401
        import sqlite3  # noqa: F401
        sys.addaudithook(_Guard(spec["temp_dir"], [spec["package_dir"]], spec.get("deny") or []))
        sys.path.insert(0, spec["package_dir"])
        mod = importlib.import_module(spec["entry"])
        fn_name = api.ENTRY_POINTS[spec["kind"]]
        if not callable(getattr(mod, fn_name, None)):
            ch.send({"op": "load_error", "error": f"the entry module defines no {fn_name}() function"})
            return
        ch.send({"op": "ready", "limits": limits, "has_match": callable(getattr(mod, "match", None))})
    except BaseException as e:  # noqa: BLE001
        try:
            ch.send({"op": "load_error", "error": f"{type(e).__name__}: {str(e)[:1000]}",
                     "traceback": traceback.format_exc()[-4000:]})
        except Exception:  # noqa: BLE001
            pass
        return
    ctx = Context(ch, spec)
    fn = getattr(mod, fn_name)
    while True:
        try:
            msg = ch.recv()
        except (EOFError, OSError):
            return
        if msg.get("op") != "call":
            return
        try:
            kind = spec["kind"]
            if kind == "parser":
                item = msg["item"]
                if callable(getattr(mod, "match", None)) and not mod.match(dict(item)):
                    ch.send({"op": "done", "result": None, "skipped": True})
                    continue
                s = msg["stream"]
                with _stream(ch, s["handle"], s["size"], item.get("name") or "") as stream:
                    value = fn(dict(item), stream, ctx)
            elif kind == "action":
                value = fn(ctx, [int(x) for x in msg.get("item_ids") or []])
            else:
                value = fn(ctx)
            ch.send({"op": "done", "result": _result_json(kind, value)})
        except (EOFError, BrokenPipeError):
            return
        except BaseException as e:  # noqa: BLE001
            try:
                ch.send({"op": "error", "error": f"{type(e).__name__}: {str(e)[:1000]}",
                         "traceback": traceback.format_exc()[-4000:]})
            except Exception:  # noqa: BLE001
                return
