"""Application state: workspace, per-case read-connection pool, write connections,
asynchronous audit writer and in-process background job threads."""
from __future__ import annotations

import json
import os
import queue
import re
import sqlite3
import threading
import time
from contextlib import contextmanager

from fastapi import HTTPException, Request

from analyser.core import audit_chain
from analyser.core.case import CASE_SUFFIX, Case, ensure_schema

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
POOL_MAX_IDLE = 8


class State:
    def __init__(self, workspace: str):
        self.workspace = os.path.abspath(workspace)
        os.makedirs(self.workspace, exist_ok=True)
        self._pools: dict[str, list[Case]] = {}
        self._lock = threading.Lock()
        self._audit_q: queue.Queue = queue.Queue()
        self._audit_thread = threading.Thread(target=self._audit_loop, name="audit-writer", daemon=True)
        self._audit_thread.start()
        self.live_jobs: set[tuple[str, int]] = set()   # (case_path, job_id) run by threads here
        self._last_search: dict[str, tuple[str, float]] = {}
        self.registered: dict[str, str] = {}   # case id -> case folder opened/created outside the workspace

    def register(self, path: str) -> str:
        """Make a case folder anywhere on disk addressable as /api/cases/{id}. Returns its id."""
        path = os.path.abspath(path)
        if not os.path.exists(os.path.join(path, "case.db")):
            raise HTTPException(404, f"Not a case folder: {path}")
        # a case that already lives in the workspace keeps its normal id (no duplicate registration)
        name = os.path.basename(path.rstrip("\\/"))
        if (os.path.normcase(os.path.dirname(path)) == os.path.normcase(self.workspace)
                and name.lower().endswith(CASE_SUFFIX)):
            return name[: -len(CASE_SUFFIX)]
        with self._lock:
            for cid, p in self.registered.items():
                if os.path.normcase(p) == os.path.normcase(path):
                    return cid
            base = os.path.basename(path.rstrip("\\/"))
            base = base[: -len(CASE_SUFFIX)] if base.lower().endswith(CASE_SUFFIX) else base
            base = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip("-.") or "case"
            cid, i = base, 2
            while cid in self.registered or os.path.exists(os.path.join(self.workspace, cid + CASE_SUFFIX)):
                cid, i = f"{base}-{i}", i + 1
            self.registered[cid] = path
            return cid

    # ------------------------------------------------------------ case paths
    def case_path(self, cid: str) -> str:
        if not cid or not _ID_RE.match(cid) or ".." in cid:
            raise HTTPException(404, f"Case not found: {cid}")
        if cid in self.registered:
            path = self.registered[cid]
            if not os.path.exists(os.path.join(path, "case.db")):
                raise HTTPException(404, f"Case folder is no longer available: {path}")
            ensure_schema(os.path.join(path, "case.db"))
            return path
        path = os.path.abspath(os.path.join(self.workspace, cid + CASE_SUFFIX))
        if os.path.dirname(path) != self.workspace:
            raise HTTPException(404, f"Case not found: {cid}")
        if not os.path.exists(os.path.join(path, "case.db")):
            raise HTTPException(404, f"Case not found: {cid}")
        ensure_schema(os.path.join(path, "case.db"))
        return path

    # ----------------------------------------------------------- connections
    @contextmanager
    def ro(self, cid: str):
        """Pooled read-only Case (thread-safe checkout/checkin)."""
        path = self.case_path(cid)
        with self._lock:
            pool = self._pools.setdefault(path, [])
            case = pool.pop() if pool else None
        if case is None:
            try:
                case = Case(path, readonly=True)
            except (sqlite3.Error, FileNotFoundError) as e:
                raise HTTPException(503, f"Case database unavailable: {e}")
        reusable = True
        try:
            yield case
        finally:
            try:
                if case.db.in_transaction:
                    case.db.rollback()
            except sqlite3.Error:
                reusable = False
            with self._lock:
                if reusable and len(pool) < POOL_MAX_IDLE:
                    pool.append(case)
                    case = None
            if case is not None:
                case.close()

    @contextmanager
    def rw(self, cid: str | None = None, path: str | None = None):
        """Short-lived read-write Case; commits on success, rolls back on error."""
        path = path or self.case_path(cid)
        case = Case(path)
        try:
            yield case
            case.db.commit()
        except BaseException:
            try:
                case.db.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            case.close()

    def drop_pool(self, path: str):
        with self._lock:
            pool = self._pools.pop(path, [])
        for c in pool:
            c.close()

    def close(self):
        with self._lock:
            pools, self._pools = self._pools, {}
        for pool in pools.values():
            for c in pool:
                c.close()

    # ----------------------------------------------------------------- audit
    def audit(self, path: str, action: str, actor: str | None = None, target=None, detail: dict | None = None):
        """Fire-and-forget audit record (never blocks a request on the write lock)."""
        self._audit_q.put((path, time.time(), actor, action, None if target is None else str(target),
                           json.dumps(detail) if detail else None))

    def audit_search(self, path: str, actor, q: str, filters: dict):
        key = json.dumps([q, filters], sort_keys=True)
        now = time.time()
        last = self._last_search.get(path)
        if last and last[0] == key and now - last[1] < 120:
            return
        self._last_search[path] = (key, now)
        detail = {"q": q} if q else {}
        f = {k: v for k, v in (filters or {}).items() if v not in (None, [], "", False)}
        if f:
            detail["filters"] = f
        self.audit(path, "search", actor, None, detail)

    def audit_flush(self, timeout: float = 10.0):
        end = time.time() + timeout
        while self._audit_q.unfinished_tasks and time.time() < end:
            time.sleep(0.01)

    def _audit_loop(self):
        while True:
            first = self._audit_q.get()
            batch = [first]
            try:
                while len(batch) < 500:
                    batch.append(self._audit_q.get_nowait())
            except queue.Empty:
                pass
            by_path: dict[str, list] = {}
            for rec in batch:
                by_path.setdefault(rec[0], []).append(rec[1:])
            for path, rows in by_path.items():
                try:
                    con = sqlite3.connect(os.path.join(path, "case.db"), timeout=60)
                    con.execute("PRAGMA busy_timeout=60000")
                    con.executemany("INSERT INTO audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)", rows)
                    audit_chain.safe_seal(con)   # hash-chain the batch in the same transaction (single writer)
                    con.commit()
                    con.close()
                except Exception:
                    pass
            for _ in batch:
                self._audit_q.task_done()

    # ------------------------------------------------------------------ jobs
    def start_job_thread(self, path: str, job_id: int, fn, *args):
        key = (path, job_id)
        self.live_jobs.add(key)

        def runner():
            try:
                fn(*args)
            finally:
                self.live_jobs.discard(key)

        t = threading.Thread(target=runner, name=f"job-{job_id}", daemon=True)
        t.start()
        return t


def actor_of(request: Request) -> str | None:
    a = request.headers.get("X-Examiner")
    return a[:120] if a else None


def state_of(request: Request) -> State:
    return request.app.state.ca


# --------------------------------------------------------------- recovery
def pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        h = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def recover_jobs(workspace: str) -> int:
    """Mark jobs left 'running' by a dead process as failed. Thread jobs (keywords/verify/export) run inside the
    server process, so at startup any of them whose recorded pid is this process or not alive is orphaned;
    ingest jobs run detached and are only failed when their process is gone. Returns the number fixed."""
    from analyser.core.case import list_cases
    fixed = 0
    me = os.getpid()
    for c in list_cases(workspace):
        if c.get("error"):
            continue
        try:
            con = sqlite3.connect(os.path.join(c["path"], "case.db"), timeout=5)
            con.execute("PRAGMA busy_timeout=5000")
            rows = con.execute("SELECT id, kind, pid FROM jobs WHERE status='running'").fetchall()
            dead = [jid for jid, kind, pid in rows if (kind != "ingest" and pid == me) or not pid_alive(pid)]
            if dead:
                now = time.time()
                con.executemany("UPDATE jobs SET status='failed', message='interrupted (server restarted)', "
                                "finished_at=? WHERE id=? AND status='running'", [(now, j) for j in dead])
                con.executemany("UPDATE evidence SET status='failed' WHERE status='running' AND id IN "
                                "(SELECT json_extract(params,'$.evidence_id') FROM jobs WHERE id=? AND kind='ingest')",
                                [(j,) for j in dead])
                con.execute("INSERT INTO audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
                            (now, None, "job.interrupted", None, json.dumps({"jobs": dead})))
                con.commit()
                fixed += len(dead)
            con.close()
        except sqlite3.Error:
            continue
    return fixed
