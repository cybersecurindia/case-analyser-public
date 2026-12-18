"""Parent side of plugin execution: start / kill the worker process, service its requests, validate results.

Nothing a plugin returns is trusted: frames are JSON (never pickle), size-capped, and every artifact / comm / text /
tag / report block is validated (types, sizes, ranges, permissions) before the runner writes anything. A worker
that exceeds its time limit is killed; one that crashes (or exceeds its memory limit) is reported and replaced for
the next item - the caller (ingest, a job) carries on.
"""
from __future__ import annotations

import json
import math
import multiprocessing
import os
import re
import shutil
import tempfile
import threading
import time

from analyser.core.categories import ARTIFACT_TYPES, CATEGORIES

from . import api
from . import child as C

START_TIMEOUT = 60.0
MAX_TS = 4102444800.0          # 2100-01-01
MIN_TS = -2208988800.0         # 1900-01-01
_ALLOWED_CATS = set(CATEGORIES) | set(ARTIFACT_TYPES.values())
_env_lock = threading.Lock()
ITEM_COLS = ("id, name, vpath, ext, size, mime, category, md5, sha1, sha256, ctime, mtime, atime, doc_time, status, "
             "evidence_id, parent_id, is_dir, stored, archive_depth")


class ResultError(ValueError):
    pass


# ======================================================================================= validation
def _s(v, field: str, limit: int, required: bool = False) -> str | None:
    if v is None:
        if required:
            raise ResultError(f"{field} is required")
        return None
    if not isinstance(v, str):
        raise ResultError(f"{field} must be text")
    return v[:limit]


def _ts(v, field: str = "ts"):
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ResultError(f"{field} must be epoch seconds (number) or null")
    if not MIN_TS <= v <= MAX_TS:
        raise ResultError(f"{field} {v} is outside 1900..2100 (epoch seconds expected)")
    return float(v)


def validate_artifact(a) -> dict:
    if not isinstance(a, dict):
        raise ResultError("artifact must be an object (use api.artifact())")
    typ = a.get("type")
    if not isinstance(typ, str) or not api.TYPE_RE.match(typ) or len(typ) > api.LIMITS["type_chars"]:
        raise ResultError(f"artifact type {typ!r} is not a dotted lower-case name")
    cat = a.get("category") or ARTIFACT_TYPES.get(typ) or "Data File"
    if cat not in _ALLOWED_CATS:
        raise ResultError(f"artifact category {cat!r} is not a known category")
    data = a.get("data") if a.get("data") is not None else {}
    if not isinstance(data, dict):
        raise ResultError("artifact data must be an object")
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=False)
    if len(raw.encode("utf-8")) > api.LIMITS["artifact_json_bytes"]:
        raise ResultError(f"artifact data is larger than {api.LIMITS['artifact_json_bytes'] // 1024} KB")
    return {"type": typ, "category": cat, "ts": _ts(a.get("ts")),
            "title": (_s(a.get("title"), "title", api.LIMITS["title_chars"]) or "").strip() or typ,
            "data": data, "locator": _s(a.get("locator"), "locator", api.LIMITS["locator_chars"])}


def validate_parse_result(res, permissions) -> dict:
    """{artifacts, comms, texts} validated; raises ResultError on anything malformed."""
    if res is None:
        return {"artifacts": [], "comms": [], "texts": []}
    if not isinstance(res, dict):
        raise ResultError("result must be api.Result")
    arts = res.get("artifacts") or []
    comms = res.get("comms") or []
    texts = res.get("texts") or []
    if not all(isinstance(x, list) for x in (arts, comms, texts)):
        raise ResultError("result artifacts / comms / texts must be lists")
    if (arts or comms or texts) and "write_artifacts" not in permissions:
        raise ResultError("the plugin returned records but did not declare the 'write_artifacts' permission")
    if len(arts) > api.LIMITS["artifacts_per_call"]:
        raise ResultError(f"more than {api.LIMITS['artifacts_per_call']} artifacts in one result")
    if len(comms) > api.LIMITS["comms_per_call"]:
        raise ResultError(f"more than {api.LIMITS['comms_per_call']} comms in one result")
    if len(texts) > api.LIMITS["texts_per_call"]:
        raise ResultError(f"more than {api.LIMITS['texts_per_call']} texts in one result")
    out_a = [validate_artifact(a) for a in arts]
    out_c = []
    for c in comms:
        if not isinstance(c, dict):
            raise ResultError("comm must be an object (use api.comm())")
        ai = c.get("artifact_index")
        if isinstance(ai, bool) or not isinstance(ai, int) or not 0 <= ai < len(out_a):
            raise ResultError(f"comm artifact_index {ai!r} does not point at an artifact of this result")
        s, r = _s(c.get("sender"), "sender", 500), _s(c.get("recipient"), "recipient", 500)
        if not s or not r:
            continue
        out_c.append({"channel": _s(c.get("channel"), "channel", 40) or "chat", "sender": s, "recipient": r,
                      "ts": _ts(c.get("ts")), "artifact_index": ai})
    out_t = []
    for t in texts:
        if not isinstance(t, dict) or not isinstance(t.get("text"), str):
            raise ResultError("text entries must be api.text(...)")
        if len(t["text"]) > api.LIMITS["text_chars"]:
            raise ResultError(f"extracted text longer than {api.LIMITS['text_chars']} characters")
        if t["text"].strip():
            out_t.append({"text": t["text"], "locator": _s(t.get("locator"), "locator", api.LIMITS["locator_chars"]),
                          "title": _s(t.get("title"), "title", api.LIMITS["title_chars"])})
    return {"artifacts": out_a, "comms": out_c, "texts": out_t}


def _cell(v) -> str:
    return "" if v is None else str(v)[:5000]


def validate_section(sec) -> dict:
    """A report section {title, summary, blocks} limited to the plain block types of report_render."""
    if not isinstance(sec, dict):
        raise ResultError("report() must return api.section(...)")
    title = (_s(sec.get("title"), "title", 200) or "").strip() or "Plugin section"
    blocks = sec.get("blocks") or []
    if not isinstance(blocks, list):
        raise ResultError("section blocks must be a list")
    if len(blocks) > api.LIMITS["report_blocks"]:
        raise ResultError(f"more than {api.LIMITS['report_blocks']} blocks")
    out = []
    rows_total = 0
    for i, b in enumerate(blocks):
        if not isinstance(b, dict) or b.get("t") not in api.REPORT_BLOCKS:
            raise ResultError(f"block {i}: type must be one of {', '.join(api.REPORT_BLOCKS)}")
        t = b["t"]
        if t in ("p", "subhead", "note", "heading"):
            o = {"t": t, "text": _s(b.get("text"), f"block {i} text", 20000, True)}
            if t == "p":
                o["style"] = b.get("style") if b.get("style") in ("normal", "muted", "small", "lead", "strong") \
                    else "normal"
            if t == "note":
                o["tone"] = "warn" if b.get("tone") == "warn" else "info"
            if t == "heading":
                o["level"] = 3
        elif t == "kv":
            rows = b.get("rows") or []
            if not isinstance(rows, list):
                raise ResultError(f"block {i}: rows must be a list")
            o = {"t": "kv", "rows": [{"k": _cell(r.get("k"))[:300], "v": _cell(r.get("v"))} for r in rows[:500]
                                     if isinstance(r, dict)]}
        elif t == "stats":
            o = {"t": "stats", "items": [[_cell(x[0])[:100], _cell(x[1])[:100]] for x in (b.get("items") or [])[:50]
                                         if isinstance(x, (list, tuple)) and len(x) == 2]}
        elif t == "list":
            o = {"t": "list", "items": [_cell(x) for x in (b.get("items") or [])[:2000]]}
        else:   # table
            cols = b.get("columns") or []
            rows = b.get("rows") or []
            if not isinstance(cols, list) or not isinstance(rows, list) or not cols:
                raise ResultError(f"block {i}: a table needs columns and rows lists")
            rows_total += len(rows)
            if rows_total > api.LIMITS["report_table_rows"]:
                raise ResultError(f"more than {api.LIMITS['report_table_rows']} table rows")
            nc = []
            for c in cols[:30]:
                c = c if isinstance(c, dict) else {"label": c}
                nc.append({"label": _cell(c.get("label"))[:100], "mono": bool(c.get("mono")),
                           "align": "right" if c.get("align") == "right" else None})
            o = {"t": "table", "columns": nc, "empty": _cell(b.get("empty") or "No rows.")[:200],
                 "rows": [[_cell(v) for v in (r if isinstance(r, list) else [r])[:len(nc)]] +
                          [""] * max(0, len(nc) - len(r if isinstance(r, list) else [r])) for r in rows]}
        out.append(o)
    return {"title": title, "summary": _s(sec.get("summary"), "summary", 2000), "blocks": out}


def validate_tag(tag, note) -> tuple[str, str | None]:
    if not isinstance(tag, str) or not tag.strip():
        raise ResultError("tag name must be non-empty text")
    t = " ".join(tag.split())
    if len(t) > api.LIMITS["tag_chars"]:
        raise ResultError(f"tag name longer than {api.LIMITS['tag_chars']} characters")
    return t, (None if note is None else str(note)[:api.LIMITS["note_chars"]])


# ======================================================================================= case access
def display_path(vpath: str) -> str:
    return re.sub(r"^ev\d+:", "", vpath or "") or "/"


def item_dict(r) -> dict:
    return {"id": r["id"], "name": r["name"], "path": display_path(r["vpath"]), "ext": r["ext"] or "",
            "size": r["size"] or 0, "mime": r["mime"] or "", "category": r["category"] or "", "md5": r["md5"],
            "sha1": r["sha1"], "sha256": r["sha256"], "ctime": r["ctime"], "mtime": r["mtime"], "atime": r["atime"],
            "doc_time": r["doc_time"], "status": r["status"], "evidence_id": r["evidence_id"],
            "parent_id": r["parent_id"], "is_dir": bool(r["is_dir"])}


class CaseAccess:
    """Services the worker's requests for one run, enforcing the plugin's declared permissions.

    Writes requested through ctx.add_artifact / ctx.add_tag are validated and BUFFERED here; the runner commits them
    only when the call finished successfully (a failing / timed-out run writes nothing)."""

    def __init__(self, case, permissions, on_log=None, on_progress=None):
        self.case = case
        self.db = case.db
        self.permissions = set(permissions or ())
        self.handles: dict[int, dict] = {}
        self.next_handle = 1
        self.artifacts: list[tuple[int, dict]] = []
        self.tags: list[tuple[int, str, str | None]] = []
        self.log_lines: list[str] = []
        self.on_log = on_log
        self.on_progress = on_progress
        self.reads = 0
        self.bytes_read = 0

    # ------------------------------------------------------------------ handles
    def open_item(self, item_id: int) -> dict:
        from analyser.api import content
        r = self.db.execute(f"SELECT {ITEM_COLS} FROM items WHERE id=?", (int(item_id),)).fetchone()
        if r is None:
            raise api.PluginError(f"item {item_id} not found")
        if r["is_dir"]:
            raise api.PluginError(f"item {item_id} is a folder")
        src = content.locate(self.case, r)
        if src is None:
            raise api.PluginError(f"the content of item {item_id} is not available (not stored in the case and the "
                                  "source is not reachable)")
        h = self.next_handle
        self.next_handle += 1
        ent = {"src": src, "size": int(src[2]), "item_id": int(item_id), "f": None, "cm": None}
        if src[0] == "file":
            ent["f"] = open(src[1], "rb")
        elif src[0] == "image":
            cm = content._open_image(src[1])
            ent["cm"] = cm
            ent["f"] = cm.__enter__()
        self.handles[h] = ent
        return {"handle": h, "size": ent["size"], "name": r["name"]}

    def read(self, handle: int, offset: int, n: int) -> bytes:
        ent = self.handles.get(handle)
        if ent is None:
            raise api.PluginError("stream is closed")
        offset, n = max(0, int(offset)), max(0, min(int(n), C.READ_CHUNK))
        if offset >= ent["size"] or n == 0:
            return b""
        n = min(n, ent["size"] - offset)
        self.reads += 1
        if ent["f"] is not None:
            ent["f"].seek(offset)
            b = ent["f"].read(n)
        else:
            b = self.case.cas.read(ent["src"][1], offset, offset + n)
        self.bytes_read += len(b)
        return b

    def close_handle(self, handle: int):
        ent = self.handles.pop(handle, None)
        if not ent:
            return
        try:
            if ent["cm"] is not None:
                ent["cm"].__exit__(None, None, None)
            elif ent["f"] is not None:
                ent["f"].close()
        except Exception:  # noqa: BLE001
            pass

    def close_all(self):
        for h in list(self.handles):
            self.close_handle(h)

    # ------------------------------------------------------------------ requests
    def _need(self, perm):
        if perm not in self.permissions:
            raise PermissionError(f"this plugin did not declare the '{perm}' permission in plugin.json")

    def handle(self, method: str, a: dict):
        if method == "log":
            line = str(a.get("message") or "")[:2000]
            if len(self.log_lines) < api.LIMITS["log_lines"]:
                self.log_lines.append(line)
            if self.on_log:
                self.on_log(line)
            return None
        if method == "progress":
            if self.on_progress:
                self.on_progress(a.get("done"), a.get("total"), a.get("message"))
            return None
        if method == "close":
            self.close_handle(int(a.get("handle") or 0))
            return None
        if method == "items":
            self._need("read_items")
            return self._items(a)
        if method == "item":
            self._need("read_items")
            r = self.db.execute(f"SELECT {ITEM_COLS} FROM items WHERE id=?", (int(a.get("item_id")),)).fetchone()
            return item_dict(r) if r else None
        if method == "open":
            self._need("read_items")
            return self.open_item(int(a.get("item_id")))
        if method == "artifacts":
            self._need("read_artifacts")
            return self._artifacts(a)
        if method == "comms":
            self._need("read_artifacts")
            return self._comms(a)
        if method == "add_artifact":
            self._need("write_artifacts")
            iid = int(a.get("item_id"))
            if not self.db.execute("SELECT 1 FROM items WHERE id=?", (iid,)).fetchone():
                raise api.PluginError(f"item {iid} not found")
            if len(self.artifacts) >= api.LIMITS["artifacts_per_call"]:
                raise api.PluginError("too many artifacts in one run")
            self.artifacts.append((iid, validate_artifact(a.get("artifact"))))
            return None
        if method == "add_tag":
            self._need("write_tags")
            iid = int(a.get("item_id"))
            if not self.db.execute("SELECT 1 FROM items WHERE id=?", (iid,)).fetchone():
                raise api.PluginError(f"item {iid} not found")
            if len(self.tags) >= api.LIMITS["tags_per_run"]:
                raise api.PluginError("too many tags in one run")
            t, n = validate_tag(a.get("tag"), a.get("note"))
            self.tags.append((iid, t, n))
            return None
        raise api.PluginError(f"unknown request {method!r}")

    @staticmethod
    def _lim(a) -> int:
        try:
            return max(1, min(500, int(a.get("limit") or 500)))
        except (TypeError, ValueError):
            return 500

    @staticmethod
    def _list(v) -> list | None:
        if v is None:
            return None
        return [v] if not isinstance(v, list) else v[:1000]

    def _items(self, a) -> list[dict]:
        sql = f"SELECT {ITEM_COLS} FROM items WHERE id > ?"
        args: list = [int(a.get("after_id") or 0)]
        for col, key in (("category", "category"), ("ext", "ext"), ("mime", "mime")):
            vals = self._list(a.get(key))
            if vals:
                sql += f" AND {col} IN ({','.join('?' * len(vals))})"
                args += [str(v).lower().lstrip(".") if key == "ext" else str(v) for v in vals]
        if a.get("name_like"):
            sql += " AND name LIKE ?"
            args.append(str(a["name_like"]))
        ids = self._list(a.get("ids"))
        if ids is not None:
            ids = [int(x) for x in ids]
            sql += f" AND id IN ({','.join('?' * len(ids))})" if ids else " AND 0"
            args += ids
        sql += " ORDER BY id LIMIT ?"
        args.append(self._lim(a))
        return [item_dict(r) for r in self.db.execute(sql, args)]

    def _artifacts(self, a) -> list[dict]:
        sql = "SELECT id, item_id, type, category, ts, title, data, locator FROM artifacts WHERE id > ?"
        args: list = [int(a.get("after_id") or 0)]
        types = self._list(a.get("type"))
        if types:
            sql += f" AND type IN ({','.join('?' * len(types))})"
            args += [str(t) for t in types]
        if a.get("item_id") is not None:
            sql += " AND item_id=?"
            args.append(int(a["item_id"]))
        sql += " ORDER BY id LIMIT ?"
        args.append(self._lim(a))
        out = []
        for r in self.db.execute(sql, args):
            try:
                data = json.loads(r[6] or "{}")
            except ValueError:
                data = {}
            out.append({"id": r[0], "item_id": r[1], "type": r[2], "category": r[3], "ts": r[4], "title": r[5],
                        "data": data, "locator": r[7]})
        return out

    def _comms(self, a) -> list[dict]:
        sql = "SELECT id, item_id, artifact_id, channel, sender, recipient, ts FROM comms WHERE id > ?"
        args: list = [int(a.get("after_id") or 0)]
        ch = self._list(a.get("channel"))
        if ch:
            sql += f" AND channel IN ({','.join('?' * len(ch))})"
            args += [str(c) for c in ch]
        sql += " ORDER BY id LIMIT ?"
        args.append(self._lim(a))
        return [{"id": r[0], "item_id": r[1], "artifact_id": r[2], "channel": r[3], "sender": r[4], "recipient": r[5],
                 "ts": r[6]} for r in self.db.execute(sql, args)]


# ======================================================================================= worker process
def deny_paths(case) -> list[str]:
    """Folders the worker must not read directly: the case, its workspace, the app data folder, evidence roots."""
    out = [case.path, os.path.dirname(os.path.abspath(case.path))]
    try:
        from analyser.runtime import data_dir
        out.append(data_dir(False))
    except Exception:  # noqa: BLE001
        pass
    try:
        for (root,) in case.db.execute("SELECT DISTINCT source_root FROM evidence"):
            if root:
                out.append(root if os.path.isdir(root) else os.path.dirname(root))
    except Exception:  # noqa: BLE001
        pass
    # never deny a folder that holds the Python runtime or the product itself (imports must keep working)
    import sys
    import analyser
    keep = [os.path.abspath(x) for x in (sys.prefix, sys.base_prefix, sys.exec_prefix,
                                         os.path.dirname(os.path.dirname(os.path.abspath(analyser.__file__))))]

    def holds_runtime(p: str) -> bool:
        p = os.path.abspath(p).rstrip("\\/")
        return any(k == p or k.startswith(p + os.sep) for k in keep)
    return sorted({os.path.abspath(p) for p in out if p and not holds_runtime(p)})


class Worker:
    """One plugin worker process. ``call()`` never raises for plugin failures: it returns
    ``{"status": "ok" | "error" | "timeout" | "crash", "result"?, "error"?, "traceback"?, "seconds"}``."""

    def __init__(self, rec: dict, access: CaseAccess, params: dict, case_info: dict, deny: list[str]):
        man = rec["manifest"]
        self.rec, self.man, self.access = rec, man, access
        self.temp_dir = tempfile.mkdtemp(prefix="ca_plugin_")
        self.spec = {"package_dir": rec["dir"], "entry": man["entry"], "kind": man["kind"],
                     "temp_dir": self.temp_dir, "deny": deny, "memory_mb": man["limits"]["memory_mb"],
                     "permissions": man["permissions"], "params": params, "case": case_info,
                     "plugin": {"id": man["id"], "version": man["version"], "sha256": rec.get("sha256"),
                                "kind": man["kind"]}}
        self.proc = None
        self.conn = None
        self.limits_applied: dict = {}
        self.starts = 0

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> dict | None:
        """Start the worker; returns None when ready, else {"status": "error"/"crash", "error"}."""
        ctx = multiprocessing.get_context("spawn")
        parent, child = ctx.Pipe(duplex=True)
        self.proc = ctx.Process(target=C.main, args=(child, self.spec), daemon=True,
                                name=f"plugin-{self.man['id']}")
        with _env_lock:          # deterministic str hashing in the worker (set / dict ordering of strings)
            old = os.environ.get("PYTHONHASHSEED")
            os.environ["PYTHONHASHSEED"] = "0"
            try:
                self.proc.start()
            finally:
                if old is None:
                    os.environ.pop("PYTHONHASHSEED", None)
                else:
                    os.environ["PYTHONHASHSEED"] = old
        child.close()
        self.conn = parent
        self.starts += 1
        if not parent.poll(START_TIMEOUT):
            self.kill()
            return {"status": "timeout", "load": True, "error": f"the plugin did not load within {START_TIMEOUT:g} s"}
        try:
            msg = self._recv()
        except (EOFError, OSError, ValueError):
            self.kill()
            return {"status": "crash", "load": True, "error": "the plugin process exited while loading"}
        if msg.get("op") == "ready":
            self.limits_applied = msg.get("limits") or {}
            return None
        self.kill()
        return {"status": "error", "load": True,
                "error": "plugin failed to load: " + str(msg.get("error") or "unknown error"),
                "traceback": msg.get("traceback")}

    def alive(self) -> bool:
        return self.proc is not None and self.proc.is_alive()

    def kill(self):
        p, self.proc = self.proc, None
        c, self.conn = self.conn, None
        if c is not None:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass
        if p is not None:
            try:
                p.kill()
                p.join(5)
            except Exception:  # noqa: BLE001
                pass
        self.access.close_all()

    def close(self):
        if self.conn is not None and self.alive():
            try:
                self.conn.send_bytes(json.dumps({"op": "exit"}).encode())
                self.proc.join(2)
            except Exception:  # noqa: BLE001
                pass
        self.kill()
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    # ------------------------------------------------------------------ calls
    def _recv(self) -> dict:
        b = self.conn.recv_bytes(C.MAX_FRAME)
        v = json.loads(b.decode("utf-8"))
        if not isinstance(v, dict):
            raise ValueError("bad frame")
        return v

    def _send(self, obj):
        self.conn.send_bytes(json.dumps(obj, ensure_ascii=False, allow_nan=False, default=str).encode("utf-8"))

    def call(self, payload: dict, timeout: float) -> dict:
        t0 = time.monotonic()
        if not self.alive():
            err = self.start()
            if err:
                err["seconds"] = round(time.monotonic() - t0, 3)
                return err
        deadline = time.monotonic() + timeout
        try:
            self._send({"op": "call", **payload})
            while True:
                left = deadline - time.monotonic()
                if left <= 0 or not self.conn.poll(left):
                    self.kill()
                    return {"status": "timeout", "seconds": round(time.monotonic() - t0, 3),
                            "error": f"time limit of {timeout:g} s exceeded - the plugin process was stopped"}
                msg = self._recv()
                op = msg.get("op")
                if op == "rpc":
                    self._service(msg)
                    continue
                self.access.close_all()
                if op == "done":
                    return {"status": "ok", "result": msg.get("result"), "skipped": bool(msg.get("skipped")),
                            "seconds": round(time.monotonic() - t0, 3)}
                if op == "error":
                    return {"status": "error", "error": str(msg.get("error") or "error")[:2000],
                            "traceback": str(msg.get("traceback") or "")[-4000:],
                            "seconds": round(time.monotonic() - t0, 3)}
                raise ValueError(f"unexpected message {op!r}")
        except (EOFError, OSError, ValueError, BrokenPipeError) as e:
            code = self.proc.exitcode if self.proc is not None else None
            if self.proc is not None:
                self.proc.join(2)
                code = self.proc.exitcode
            self.kill()
            why = "the plugin process crashed"
            if code is not None:
                why += f" (exit code {code}{', probably out of memory' if code in (-9, 137) else ''})"
            if isinstance(e, ValueError):
                why = f"the plugin process sent an invalid message ({str(e)[:200]}) and was stopped"
            return {"status": "crash", "error": why, "seconds": round(time.monotonic() - t0, 3)}

    def _service(self, msg: dict):
        method = str(msg.get("method") or "")
        a = msg.get("args") if isinstance(msg.get("args"), dict) else {}
        if method == "read":
            try:
                b = self.access.read(int(a.get("handle") or 0), int(a.get("offset") or 0), int(a.get("n") or 0))
                self.conn.send_bytes(b"\x00" + b)
            except Exception as e:  # noqa: BLE001
                self.conn.send_bytes(b"\x01" + json.dumps({"error": f"{type(e).__name__}: {e}"[:500]}).encode())
            return
        try:
            v = self.access.handle(method, a)
            self._send({"ok": True, "value": v})
        except PermissionError as e:
            self._send({"ok": False, "permission": True, "error": str(e)})
        except (api.PluginError, ResultError) as e:
            self._send({"ok": False, "error": str(e)})
        except (TypeError, ValueError) as e:
            self._send({"ok": False, "error": f"bad request: {e}"[:500]})
