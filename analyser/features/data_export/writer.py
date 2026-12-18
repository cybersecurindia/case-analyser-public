"""Data export writer / job: plan into a state database in the export folder, copy every planned file (streamed,
hashed while written, re-hashed from the written copy), restore its times, render app data, write the manifest,
the log and the summary PDF, record history + audit. Resumable: the state database
``<export root>/.dx_state.sqlite`` holds the plan and every result, so an interrupted / cancelled export continues
where it stopped (folder output: per file; ZIP output: per closed volume).

Nothing is written inside the case folder except the jobs / history / audit rows.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
import traceback

from analyser.api.util import chunks, qmarks
from analyser.core.case import TOOL_NAME, TOOL_VERSION, Case

from . import manifest as M
from .names import ROOT_RESERVED, join, long_path, safe_segment
from .plan import APP_DATA_DIRS, Planner, Summary, free_space
from .request import public, request_hash

STATE = ".dx_state.sqlite"
STAGING = ".dx_staging"
PART = ".dxpart"
BLOCK = 1 << 20
MARGIN = 64 * 1024 * 1024
ZIP_OVERHEAD = 1024


class Cancelled(Exception):
    pass


class ExportError(Exception):
    pass


# ============================================================================================ state database
STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS entries (seq INTEGER PRIMARY KEY, kind TEXT, item_id INTEGER, rel TEXT, vpath TEXT,
  evidence TEXT, category TEXT, grp TEXT, dtype TEXT, status TEXT, reason TEXT, dstatus TEXT, ikind TEXT, carve TEXT,
  ranges TEXT, md5 TEXT, sha1 TEXT, sha256 TEXT, size INTEGER, ctime REAL, mtime REAL, atime REAL, src TEXT,
  dup_of TEXT, create_empty INTEGER, query TEXT);
CREATE TABLE IF NOT EXISTS results (seq INTEGER PRIMARY KEY, result TEXT, out_sha256 TEXT, out_md5 TEXT,
  bytes INTEGER, verified TEXT, note TEXT, volume INTEGER, at REAL);
CREATE TABLE IF NOT EXISTS extra_files (id INTEGER PRIMARY KEY, seq INTEGER, n INTEGER, kind TEXT, rel TEXT,
  item_id INTEGER, vpath TEXT, section TEXT, bytes INTEGER, sha256 TEXT, case_sha256 TEXT, verified TEXT,
  result TEXT, note TEXT, volume INTEGER);
CREATE TABLE IF NOT EXISTS volumes (n INTEGER PRIMARY KEY, name TEXT, closed INTEGER DEFAULT 0, bytes INTEGER,
  sha256 TEXT, members INTEGER);
CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, at REAL, level TEXT, msg TEXT);
"""
ENTRY_COLS = ["seq", "kind", "item_id", "rel", "vpath", "evidence", "category", "grp", "dtype", "status", "reason",
              "dstatus", "ikind", "carve", "ranges", "md5", "sha1", "sha256", "size", "ctime", "mtime", "atime", "src",
              "dup_of", "create_empty", "query"]


def open_state(root: str) -> sqlite3.Connection:
    st = sqlite3.connect(os.path.join(root, STATE), timeout=30, check_same_thread=False)
    st.row_factory = sqlite3.Row
    st.execute("PRAGMA journal_mode=DELETE")
    st.execute("PRAGMA synchronous=NORMAL")
    st.executescript(STATE_SCHEMA)
    return st


def _meta(st, k, default=None):
    r = st.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
    return json.loads(r[0]) if r else default


def _set_meta(st, k, v):
    st.execute("INSERT OR REPLACE INTO meta(k, v) VALUES (?,?)", (k, json.dumps(v, default=str)))


def _entry_tuple(e) -> tuple:
    return (e.seq, e.kind, e.item_id, e.rel, e.vpath, e.evidence, e.category, e.group, e.dtype, e.status, e.reason,
            e.dstatus, e.ikind, json.dumps(e.carve, sort_keys=True) if e.carve is not None else None, e.ranges,
            e.md5, e.sha1, e.sha256, e.size, e.ctime, e.mtime, e.atime, e.src, e.dup_of,
            1 if e.create_empty else 0, json.dumps(e.query, sort_keys=True) if e.query is not None else None)


def _plan_line(e) -> str:
    return "\t".join("" if v is None else str(v) for v in (e.seq, e.kind, e.item_id, e.rel, e.status, e.reason,
                                                            e.sha256)) + "\n"


# ============================================================================================ destination checks
def _inside(child: str, parent: str) -> bool:
    try:
        c, p = os.path.realpath(child), os.path.realpath(parent)
    except OSError:
        return False
    if os.name == "nt":
        c, p = c.lower(), p.lower()
    return c == p or c.startswith(p.rstrip("\\/") + os.sep)


def check_dest(con, case_path: str, dest: str) -> None:
    if _inside(dest, case_path):
        raise ExportError("The destination is inside the case folder - choose a folder outside the case")
    for (root,) in con.execute("SELECT source_root FROM evidence"):
        if root and os.path.isdir(root) and _inside(dest, root):
            raise ExportError(f"The destination is inside an evidence source folder ({root}) - choose another "
                              "folder (evidence must not be written to)")
    # single-file evidence (mobile extraction file, e.g. a UFD/UFDX descriptor whose extraction files sit beside
    # it): its folder holds the acquisition files, so it is protected like an evidence folder
    try:
        rows = con.execute("SELECT e.source_root FROM evidence e JOIN evidence_source s ON s.evidence_id = e.id "
                           "WHERE s.kind = 'file'").fetchall()
    except Exception:  # noqa: BLE001 - older case without the table
        rows = []
    for (root,) in rows:
        folder = os.path.dirname(root or "")
        if folder and os.path.isdir(folder) and _inside(dest, folder):
            raise ExportError(f"The destination is inside the folder that holds the mobile extraction ({folder}) - "
                              "choose another folder (acquisition files must not be written beside)")


def export_root_for(dest: str, title: str) -> str:
    base = safe_segment(title, limit=120)
    root = os.path.join(dest, base)
    n = 2
    while os.path.exists(root) and (not os.path.isdir(root) or os.listdir(root)):
        root = os.path.join(dest, f"{base} ({n})")
        n += 1
    return root


# ============================================================================================ timestamps
def set_times(path: str, mtime, atime, ctime) -> str | None:
    """Restore modified / accessed (and on Windows created) times. Returns a note on failure."""
    note = None
    if mtime is not None:
        try:
            os.utime(path, (float(atime if atime is not None else mtime), float(mtime)))
        except (OSError, OverflowError, ValueError) as e:
            note = f"times not restored: {e}"
    if ctime is not None and os.name == "nt":
        try:
            _win_set_ctime(path, float(ctime))
        except Exception as e:  # noqa: BLE001 - best effort
            note = (note + "; " if note else "") + f"creation time not restored: {e}"
    return note


def _win_set_ctime(path: str, ctime: float) -> None:   # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    h = k32.CreateFileW(long_path(path), 0x0100, 0x7, None, 3, 0x02000000, None)   # FILE_WRITE_ATTRIBUTES
    if h in (None, wintypes.HANDLE(-1).value):
        raise OSError(ctypes.get_last_error(), "CreateFileW failed")
    try:
        ft = int(ctime * 10_000_000) + 116444736000000000
        c = wintypes.FILETIME(ft & 0xFFFFFFFF, ft >> 32)
        if not k32.SetFileTime(h, ctypes.byref(c), None, None):
            raise OSError(ctypes.get_last_error(), "SetFileTime failed")
    finally:
        k32.CloseHandle(h)


# ============================================================================================ content
def item_rows(con, ids: list[int]) -> dict[int, sqlite3.Row]:
    out = {}
    for part in chunks(ids, 900):
        for r in con.execute(f"SELECT * FROM items WHERE id IN ({qmarks(len(part))})", part):
            out[r["id"]] = r
    return out


def stream(case: Case, src: tuple):
    kind, ref, size = src
    if kind == "cas":
        yield from case.cas.iter_chunks(ref, 0, size)
        return
    from analyser.api import content as C
    yield from C.iter_range(case.path, src, 0, size)


def _hash_file(path: str) -> tuple[str, str, int]:
    sh, mh, n = hashlib.sha256(), hashlib.md5(), 0
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(BLOCK), b""):
            sh.update(b)
            mh.update(b)
            n += len(b)
    return sh.hexdigest(), mh.hexdigest(), n


def _check(case_sha, out_sha, reread_sha) -> str:
    if reread_sha is not None and reread_sha != out_sha:
        return "MISMATCH: the written copy differs from the data read"
    if not case_sha:
        return "verified (no case hash; SHA-256 computed at export)" if reread_sha else "not verified"
    if case_sha.lower() != out_sha:
        return "MISMATCH: differs from the SHA-256 recorded in the case"
    return "verified" if reread_sha else "matches case hash (not re-read)"


# ============================================================================================ exporter
class Exporter:
    def __init__(self, case_path: str, job_id: int, req: dict, actor: str | None, root: str | None = None,
                 history_id: int | None = None):
        self.case_path = case_path
        self.job_id = job_id
        self.req = req
        self.actor = actor
        self.root = root
        self.history_id = history_id
        self.case: Case | None = None
        self.st: sqlite3.Connection | None = None
        self.o = req["options"]
        self.out = req["output"]
        self.zip_mode = self.out["kind"] == "zip"
        self.tz = M.zone(self.o.get("timezone"))
        self._last = 0.0
        self.done = 0
        self.total = 0
        self.bytes_done = 0
        self.bytes_total = 0
        self.zw = None
        self.vol_n = 0
        self.vol_entries = 0
        self.errors: list[str] = []

    # --------------------------------------------------------------------------------- helpers
    def log(self, msg: str, level: str = "info"):
        if self.st is not None:
            self.st.execute("INSERT INTO log(at, level, msg) VALUES (?,?,?)", (time.time(), level, msg))
        if level == "error" and len(self.errors) < 1000:
            self.errors.append(msg)

    def cancelled(self) -> bool:
        r = self.case.db.execute("SELECT status FROM jobs WHERE id=?", (self.job_id,)).fetchone()
        return bool(r and r[0] == "cancelled")

    def progress(self, force: bool = False, phase: str | None = None, current: str | None = None):
        now = time.monotonic()
        if not force and now - self._last < 0.5:
            return
        self._last = now
        if self.st is not None:
            self.st.commit()
        if self.cancelled():
            raise Cancelled()
        res = {"export_root": self.root, "bytes_done": self.bytes_done, "bytes_total": self.bytes_total,
               "current": current, "history_id": self.history_id}
        kw = {"phase": phase} if phase else {}
        self.case.job_update(self.job_id, done=self.done, total=self.total,
                             message=f"{self.done:,} of {self.total:,} entries; {self.bytes_done:,} of "
                                     f"{self.bytes_total:,} bytes", result=res, **kw)

    # --------------------------------------------------------------------------------- run
    def run(self):
        self.case = Case(self.case_path)
        try:
            self.case.job_update(self.job_id, status="running", phase="plan", started_at=time.time(),
                                 pid=os.getpid())
            self._prepare()
            self._write_all()
            self._finish()
        except BaseException as exc:  # noqa: BLE001
            self._fail(exc)
        finally:
            for c in (self.st,):
                try:
                    if c is not None:
                        c.commit()
                        c.close()
                except Exception:  # noqa: BLE001
                    pass
            if self.case is not None:
                self.case.close()

    def _history(self, **fields):
        if self.history_id is None:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        self.case.db.execute(f"UPDATE data_exports SET {sets} WHERE id=?", [*fields.values(), self.history_id])
        self.case.db.commit()

    def _prepare(self):
        con = self.case.db
        resume = self.root is not None and os.path.isfile(os.path.join(self.root, STATE))
        if not resume:
            dest = self.out["dest"]
            check_dest(con, self.case_path, dest)
            self.root = export_root_for(dest, self.req["title"])
            os.makedirs(long_path(self.root), exist_ok=True)
        else:
            check_dest(con, self.case_path, self.root)
        self.st = open_state(self.root)
        if resume:
            if _meta(self.st, "request_sha256") != request_hash(self.req):
                raise ExportError("The export folder belongs to a different export request - cannot resume")
            self.log(f"resumed by job {self.job_id}")
            self.case.audit("data_export.resume", actor=self.actor, target=self.root,
                            detail={"job_id": self.job_id, "history_id": self.history_id})
            self.case.db.commit()
        else:
            self._plan()
        # free space for what is left
        left = self.st.execute("SELECT COALESCE(SUM(e.size), 0), COUNT(*) FROM entries e LEFT JOIN results r "
                               "ON r.seq=e.seq WHERE e.status='export' AND e.kind='file' AND r.seq IS NULL").fetchone()
        fs = free_space(self.root)
        if fs is not None and fs < left[0] + MARGIN:
            raise ExportError(f"Not enough free space at the destination: {left[0]:,} bytes still to write, "
                              f"{fs:,} bytes free")
        self.total = self.st.execute("SELECT COUNT(*) FROM entries WHERE status='export'").fetchone()[0]
        self.bytes_total = self.st.execute("SELECT COALESCE(SUM(size),0) FROM entries WHERE status='export' AND "
                                           "kind='file'").fetchone()[0]
        self.done = self.st.execute("SELECT COUNT(*) FROM results r JOIN entries e ON e.seq=r.seq WHERE "
                                    "e.status='export'").fetchone()[0]
        self.bytes_done = self.st.execute("SELECT COALESCE(SUM(bytes),0) FROM results").fetchone()[0]
        self._history(job_id=self.job_id, status="running", export_root=self.root, message=None)

    def _plan(self):
        con = self.case.db
        st = self.st
        _set_meta(st, "request", public(self.req))
        _set_meta(st, "request_sha256", request_hash(self.req))
        _set_meta(st, "tool", f"{TOOL_NAME} {TOOL_VERSION}")
        info = {r[0]: r[1] for r in con.execute("SELECT key, value FROM case_info")}
        _set_meta(st, "case", {"name": info.get("name"), "case_number": info.get("case_number"),
                               "path": self.case_path})
        _set_meta(st, "started_at", time.time())
        _set_meta(st, "first_job_id", self.job_id)
        self.log(f"export started by {self.actor or '(examiner not set)'} - job {self.job_id}; root {self.root}")
        p = Planner(con, self.case_path, self.req)
        s = Summary()
        h = hashlib.sha256()
        buf = []
        for e in p.entries():
            s.add(e)
            h.update(_plan_line(e).encode("utf-8", "surrogatepass"))
            buf.append(_entry_tuple(e))
            if len(buf) >= 2000:
                st.executemany(f"INSERT INTO entries({','.join(ENTRY_COLS)}) VALUES ({qmarks(len(ENTRY_COLS))})",
                               buf)
                buf.clear()
                self.total = s.manifest_rows
                self.progress(phase="plan")
        if buf:
            st.executemany(f"INSERT INTO entries({','.join(ENTRY_COLS)}) VALUES ({qmarks(len(ENTRY_COLS))})", buf)
        summary = s.as_dict()
        summary["plan_sha256"] = h.hexdigest()
        _set_meta(st, "summary", summary)
        _set_meta(st, "plan_sha256", h.hexdigest())
        st.commit()
        self.log(f"planned {s.manifest_rows:,} entries: {s.files:,} files to export ({s.bytes:,} bytes), "
                 f"{s.by_status.get('manifest_only', 0):,} manifest-only, {s.by_status.get('skip', 0):,} skipped; "
                 f"plan SHA-256 {h.hexdigest()}")
        self._history(plan_sha256=h.hexdigest(), counts=json.dumps(summary["by_category"]))
        self.case.audit("data_export.start", actor=self.actor, target=self.root,
                        detail={"job_id": self.job_id, "history_id": self.history_id, "mode": self.req["mode"],
                                "title": self.req["title"], "request": public(self.req),
                                "plan_sha256": h.hexdigest(), "files": s.files, "bytes": s.bytes})
        self.case.db.commit()

    # --------------------------------------------------------------------------------- write
    def _write_all(self):
        st = self.st
        if self.zip_mode:
            self._zip_resume_cleanup()
        self.progress(force=True, phase="write")
        last = 0
        while True:
            rows = st.execute("SELECT e.* FROM entries e LEFT JOIN results r ON r.seq=e.seq WHERE r.seq IS NULL AND "
                              "e.seq > ? AND e.status='export' ORDER BY e.seq LIMIT 500", (last,)).fetchall()
            if not rows:
                break
            last = rows[-1]["seq"]
            items = item_rows(self.case.db, [r["item_id"] for r in rows if r["kind"] == "file"])
            for e in rows:
                if e["kind"] == "file":
                    self._file(e, items.get(e["item_id"]))
                elif e["kind"] == "dir":
                    self._dir(e)
                else:
                    self._render(e)
                self.done += 1
                self.progress(current=e["rel"])
        if self.zip_mode and self.zw is not None:
            self._close_volume()
        if not self.zip_mode:
            self._dir_times()
        st.commit()

    def _result(self, seq, result, out_sha=None, out_md5=None, nbytes=None, verified=None, note=None, volume=None):
        self.st.execute("INSERT OR REPLACE INTO results(seq, result, out_sha256, out_md5, bytes, verified, note, "
                        "volume, at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (seq, result, out_sha, out_md5, nbytes, verified, note, volume, time.time()))

    def _locate(self, row):
        from analyser.api import content as C
        if row is None:
            return None, "item no longer in the case (re-processed?)"
        try:
            src = C.locate(self.case, row)
        except Exception as e:  # noqa: BLE001
            return None, f"not available: {type(e).__name__}: {e}"
        if src is None:
            cs = C.content_source(self.case, row)
            lab = cs.get("label") or "content not available"
            if cs.get("source") == "image":
                return None, f"not available: source image not reachable ({cs.get('image_path')})"
            return None, f"not available: {lab}"
        return src, None

    def _file(self, e, row):
        src, why = self._locate(row)
        if src is None:
            self._result(e["seq"], "manifest only", note=why)
            self.log(f"{e['vpath']}: {why}", "warn")
            return
        if self.zip_mode:
            return self._file_zip(e, src)
        dst = join(self.root, e["rel"])
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        tmp = dst + PART
        sh, mh, n = hashlib.sha256(), hashlib.md5(), 0
        try:
            with open(tmp, "wb") as f:
                for b in stream(self.case, src):
                    f.write(b)
                    sh.update(b)
                    mh.update(b)
                    n += len(b)
                    self.bytes_done += len(b)
                    if n % (64 * BLOCK) < len(b):
                        self.progress(current=e["rel"])
            os.replace(tmp, dst)
        except Cancelled:
            _rm(tmp)
            raise
        except Exception as ex:  # noqa: BLE001
            _rm(tmp)
            msg = f"failed: {type(ex).__name__}: {ex}"
            self._result(e["seq"], "failed", note=msg)
            self.log(f"{e['vpath']} -> {e['rel']}: {msg}", "error")
            return
        out_sha = sh.hexdigest()
        reread = None
        if self.o["verify_hashes"]:
            reread = _hash_file(dst)[0]
        note = None
        if src[2] is not None and n != src[2]:
            note = f"short read: {n} of {src[2]} bytes"
        if self.o["restore_timestamps"]:
            tn = set_times(dst, e["mtime"], e["atime"], e["ctime"])
            note = "; ".join(x for x in (note, tn) if x) or None
        ver = _check(e["sha256"], out_sha, reread)
        if ver.startswith("MISMATCH"):
            self.log(f"{e['rel']}: {ver} (case {e['sha256']}, exported {out_sha})", "error")
        self._result(e["seq"], "exported", out_sha, mh.hexdigest(), n, ver, note)

    def _dir(self, e):
        if self.zip_mode:
            if e["create_empty"]:
                self._ensure_volume(0)
                self.zw.add_dir(e["rel"], e["mtime"], e["atime"], e["ctime"])
                self.vol_entries += 1
            self._result(e["seq"], "folder", volume=self.vol_n if e["create_empty"] else None)
            return
        p = join(self.root, e["rel"])
        if e["create_empty"]:
            os.makedirs(p, exist_ok=True)
        self._result(e["seq"], "folder" if (e["create_empty"] or os.path.isdir(p)) else "folder (implicit)")

    def _dir_times(self):
        if not self.o["restore_timestamps"]:
            return
        rows = self.st.execute("SELECT rel, mtime, atime, ctime FROM entries WHERE kind='dir' AND status='export'"
                               ).fetchall()
        rows.sort(key=lambda r: -r["rel"].count("/"))
        for r in rows:
            p = join(self.root, r["rel"])
            if os.path.isdir(p):
                set_times(p, r["mtime"], r["atime"], r["ctime"])

    # --------------------------------------------------------------------------------- zip
    def _vol_name(self, n: int) -> str:
        base = safe_segment(self.req["title"], limit=120)
        return f"{base}.part{n:03d}.zip" if self.out.get("split_gb") else f"{base}.zip"

    def _zip_resume_cleanup(self):
        st = self.st
        for v in st.execute("SELECT n, name FROM volumes WHERE closed=0").fetchall():
            _rm(os.path.join(self.root, v["name"]))
            st.execute("DELETE FROM results WHERE volume=?", (v["n"],))
            st.execute("DELETE FROM extra_files WHERE volume=?", (v["n"],))
            st.execute("DELETE FROM volumes WHERE n=?", (v["n"],))
            self.log(f"resume: incomplete volume {v['name']} discarded; its entries are written again")
        r = st.execute("SELECT MAX(n) FROM volumes").fetchone()
        self.vol_n = r[0] or 0
        st.commit()

    def _ensure_volume(self, size: int):
        split = self.out.get("split_gb")
        limit = int(float(split) * 1024 ** 3) if split else None
        if self.zw is not None and limit and self.vol_entries and self.zw.tell() + size + ZIP_OVERHEAD > limit:
            self._close_volume()
        if self.zw is None:
            from .zipw import ZipWriter
            self.vol_n += 1
            name = self._vol_name(self.vol_n)
            self.st.execute("INSERT OR REPLACE INTO volumes(n, name, closed) VALUES (?,?,0)", (self.vol_n, name))
            self.st.commit()
            self.zw = ZipWriter(os.path.join(self.root, name), password=self.out.get("password"), tz=self.tz)
            self.vol_entries = 0
            if limit and size + ZIP_OVERHEAD > limit:
                self.log(f"a file of {size:,} bytes is larger than the split size: volume {name} exceeds it", "warn")

    def _close_volume(self):
        from .zipw import ZipError, hash_member
        import zipfile
        zw = self.zw
        zw.close()
        self.zw = None
        n = self.vol_n
        path = os.path.join(self.root, self._vol_name(n))
        self.progress(force=True, phase="verify")
        bad = 0
        if self.o["verify_hashes"]:
            want = {r["rel"]: r for r in self.st.execute(
                "SELECT e.rel, e.seq, e.sha256, r.out_sha256 FROM results r JOIN entries e ON e.seq=r.seq WHERE "
                "r.volume=? AND e.kind='file'", (n,))}
            xw = {r["rel"]: r for r in self.st.execute("SELECT id, rel, sha256 FROM extra_files WHERE volume=?", (n,))}
            with zipfile.ZipFile(path) as zf:
                for info in zf.infolist():
                    if info.is_dir():
                        continue
                    w = want.get(info.filename)
                    x = xw.get(info.filename)
                    try:
                        got = hash_member(zf, info, self.out.get("password"))[0]
                    except (ZipError, zipfile.BadZipFile, OSError, ValueError) as ex:
                        got = None
                        self.log(f"{info.filename}: cannot be read back from {self._vol_name(n)}: {ex}", "error")
                    if w is not None:
                        ver = _check(w["sha256"], w["out_sha256"], got) if got else "MISMATCH: unreadable in ZIP"
                        self.st.execute("UPDATE results SET verified=? WHERE seq=?", (ver, w["seq"]))
                        bad += ver.startswith("MISMATCH")
                    elif x is not None:
                        ver = "verified" if got == x["sha256"] else "MISMATCH: unreadable / differs in ZIP"
                        self.st.execute("UPDATE extra_files SET verified=? WHERE id=?", (ver, x["id"]))
                        bad += ver.startswith("MISMATCH")
                    self.progress()
        sha, _, size = _hash_file(path)
        self.st.execute("UPDATE volumes SET closed=1, bytes=?, sha256=?, members=? WHERE n=?",
                        (size, sha, len(zw.members), n))
        self.st.commit()
        self.log(f"volume {self._vol_name(n)} closed: {len(zw.members)} entries, {size:,} bytes, SHA-256 {sha}"
                 + (f"; {bad} verification failure(s)" if bad else ""), "error" if bad else "info")
        self.progress(force=True, phase="write")

    def _file_zip(self, e, src):
        from analyser.core.cas import INCOMPRESSIBLE_EXT
        size = int(src[2] or 0)
        self._ensure_volume(size)
        ext = os.path.splitext(e["rel"])[1].lower().lstrip(".")
        h = self.zw.open(e["rel"], e["mtime"] if self.o["restore_timestamps"] else time.time(),
                         e["atime"] if self.o["restore_timestamps"] else None,
                         e["ctime"] if self.o["restore_timestamps"] else None,
                         compress=ext not in INCOMPRESSIBLE_EXT)
        sh, mh, n = hashlib.sha256(), hashlib.md5(), 0
        try:
            for b in stream(self.case, src):
                h.write(b)
                sh.update(b)
                mh.update(b)
                n += len(b)
                self.bytes_done += len(b)
                if n % (64 * BLOCK) < len(b):
                    self.progress(current=e["rel"])
            h.close()
        except Cancelled:
            raise
        except Exception as ex:  # noqa: BLE001 - the member is closed with what was read; recorded as failed
            try:
                h.close()
            except Exception:  # noqa: BLE001
                pass
            msg = f"failed while reading: {type(ex).__name__}: {ex} (the ZIP member holds {n} bytes)"
            self._result(e["seq"], "failed", sh.hexdigest(), mh.hexdigest(), n, None, msg, self.vol_n)
            self.log(f"{e['vpath']}: {msg}", "error")
            self.vol_entries += 1
            return
        self.vol_entries += 1
        note = f"short read: {n} of {size} bytes" if n != size else None
        ver = _check(e["sha256"], sh.hexdigest(), None) if not self.o["verify_hashes"] else "pending"
        self._result(e["seq"], "exported", sh.hexdigest(), mh.hexdigest(), n, ver, note, self.vol_n)

    def _add_tree_to_zip(self, folder: str, prefix: str, seq: int, kind: str, known: dict):
        """Add every file under ``folder`` to the ZIP as ``prefix/<rel>`` (sorted, deterministic)."""
        files = []
        for dp, dn, fn in os.walk(folder):
            dn.sort()
            for f in fn:
                files.append(os.path.join(dp, f))
        files.sort()
        k = self.st.execute("SELECT COALESCE(MAX(n), 0) FROM extra_files WHERE seq=?", (seq,)).fetchone()[0]
        for p in files:
            rel = os.path.relpath(p, folder).replace(os.sep, "/")
            arc = f"{prefix}/{rel}" if prefix else rel
            size = os.path.getsize(p)
            self._ensure_volume(size)
            st_ = os.stat(p)
            h = self.zw.open(arc, st_.st_mtime, st_.st_atime, None, compress=True)
            sh = hashlib.sha256()
            with open(p, "rb") as f:
                for b in iter(lambda: f.read(BLOCK), b""):
                    h.write(b)
                    sh.update(b)
            h.close()
            self.vol_entries += 1
            k += 1
            meta = known.get(rel) or {}
            self.st.execute("INSERT INTO extra_files(seq, n, kind, rel, item_id, vpath, section, bytes, sha256, "
                            "case_sha256, verified, result, note, volume) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (seq, k, meta.get("kind") or kind, arc, meta.get("item_id"), meta.get("vpath"),
                             meta.get("section"), size, sh.hexdigest(), meta.get("case_sha256"),
                             meta.get("verified") or "pending", meta.get("result") or "exported", meta.get("note"),
                             self.vol_n))

    # --------------------------------------------------------------------------------- renderers
    def _copy_native(self, seq: int, base_dir: str, records: dict):
        """copy_native(item_id, dest_abs_path) callback for the app-data renderer (chat attachments)."""
        def cb(item_id, dest_abs):
            row = item_rows(self.case.db, [int(item_id)]).get(int(item_id))
            src, why = self._locate(row)
            rel = os.path.relpath(dest_abs, base_dir).replace(os.sep, "/")
            if row is not None and src is not None:
                ov = self.case.db.execute("SELECT status FROM recovery_status WHERE item_id=?",
                                          (row["id"],)).fetchone() if _has(self.case.db, "recovery_status") else None
                if ov and ov[0] in ("overwritten", "no_content"):
                    src, why = None, "deleted - content overwritten; not exported"
            if src is None:
                records[rel] = {"kind": "attachment", "item_id": item_id, "result": "manifest only", "note": why,
                                "vpath": row["vpath"] if row is not None else None}
                return {"status": "manifest_only", "reason": why}
            os.makedirs(os.path.dirname(long_path(dest_abs)), exist_ok=True)
            sh, mh, n = hashlib.sha256(), hashlib.md5(), 0
            with open(long_path(dest_abs), "wb") as f:
                for b in stream(self.case, src):
                    f.write(b)
                    sh.update(b)
                    mh.update(b)
                    n += len(b)
            reread = _hash_file(long_path(dest_abs))[0] if self.o["verify_hashes"] else None
            if self.o["restore_timestamps"]:
                set_times(long_path(dest_abs), row["mtime"], row["atime"], row["ctime"])
            ver = _check(row["sha256"], sh.hexdigest(), reread)
            records[rel] = {"kind": "attachment", "item_id": item_id, "vpath": row["vpath"],
                            "case_sha256": row["sha256"], "verified": ver, "result": "exported"}
            return {"status": "exported", "sha256": sh.hexdigest()}
        return cb

    def _render(self, e):
        try:
            from . import renderers as R
        except ImportError as ex:
            self._result(e["seq"], "not rendered", note=f"renderers not available: {ex}")
            self.log(f"app data not rendered: renderers not available ({ex})", "warn")
            return
        q = json.loads(e["query"]) if e["query"] else {}
        rel = e["rel"] or ""
        if self.zip_mode:
            base = os.path.join(self.root, STAGING, str(e["seq"]))
            shutil.rmtree(base, ignore_errors=True)
        else:
            base = join(self.root, rel) if rel else self.root
        os.makedirs(base, exist_ok=True)
        records: dict = {}
        fmts = self.o["app_data_formats"]
        cancel = self.cancelled
        try:
            if e["kind"] == "app_data":
                out = R.app_data(self.case, q, base, fmts, self.o["timezone"], actor=self.actor,
                                 copy_native=self._copy_native(e["seq"], base, records), cancel=cancel)
                kind = "app data"
            else:
                out = R.deleted_db_records(self.case, q, base, [f for f in fmts if f != "kml"] or ["csv"],
                                           self.o["timezone"], actor=self.actor, cancel=cancel)
                kind = "deleted database records"
        except Exception as ex:  # noqa: BLE001
            msg = f"{type(ex).__name__}: {ex}"
            self._result(e["seq"], "failed", note=msg)
            self.log(f"{e['kind']} rendering failed: {msg}\n{traceback.format_exc(limit=3)}", "error")
            return
        if out.get("cancelled"):
            raise Cancelled()
        for f in out.get("files") or []:
            records.setdefault(f["path"], {"kind": kind, "section": f.get("section"), "verified": "computed at "
                                           "export (derived listing, no case hash)", "result": "rendered",
                                           "note": f"{f.get('rows')} rows" if f.get("rows") is not None else None})
        if self.zip_mode:
            self._add_tree_to_zip(base, rel, e["seq"], kind, records)
            shutil.rmtree(base, ignore_errors=True)
        else:
            k = 0
            for relf in sorted(records):
                p = os.path.join(base, *relf.split("/"))
                if not os.path.isfile(long_path(p)):
                    continue
                k += 1
                meta = records[relf]
                sha, _, size = _hash_file(long_path(p))
                self.st.execute("INSERT INTO extra_files(seq, n, kind, rel, item_id, vpath, section, bytes, sha256, "
                                "case_sha256, verified, result, note, volume) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
                                (e["seq"], k, meta.get("kind"), f"{rel}/{relf}" if rel else relf, meta.get("item_id"),
                                 meta.get("vpath"), meta.get("section"), size, sha, meta.get("case_sha256"),
                                 meta.get("verified"), meta.get("result"), meta.get("note")))
            for relf, meta in records.items():
                if meta.get("result") == "manifest only":
                    k += 1
                    self.st.execute("INSERT INTO extra_files(seq, n, kind, rel, item_id, vpath, result, note) VALUES "
                                    "(?,?,?,?,?,?,?,?)", (e["seq"], k, "attachment", f"{rel}/{relf}" if rel else relf,
                                                          meta.get("item_id"), meta.get("vpath"), "manifest only",
                                                          meta.get("note")))
        rows = out.get("rows") or {}
        nrows = sum(v for v in rows.values() if isinstance(v, int)) if isinstance(rows, dict) else rows
        _set_meta(self.st, f"render_{e['seq']}", {k: out.get(k) for k in ("rows", "conversations", "attachments",
                                                                         "warnings", "zone", "databases", "tables",
                                                                         "by_source")})
        for w in out.get("warnings") or []:
            self.log(f"{kind}: {w}", "warn")
        self._result(e["seq"], "rendered", nbytes=None, note=f"{nrows} rows; {len(out.get('files') or [])} files",
                     volume=self.vol_n if self.zip_mode else None)

    # --------------------------------------------------------------------------------- finish
    def _counts(self) -> dict:
        out: dict = {}
        for cat, status, result, n in self.st.execute(
                "SELECT COALESCE(e.category, 'Unknown'), e.status, COALESCE(r.result, ''), COUNT(*) FROM entries e "
                "LEFT JOIN results r ON r.seq=e.seq WHERE e.kind='file' GROUP BY 1, 2, 3"):
            key = {"exported": "exported", "manifest only": "manifest_only", "failed": "failed"}.get(
                result, "manifest_only" if status == "manifest_only" else "skipped" if status == "skip" else
                "not_exported")
            d = out.setdefault(cat, {})
            d[key] = d.get(key, 0) + n
        return out

    def _finish(self):
        st, root = self.st, self.root
        self.progress(force=True, phase="manifest")
        summary = _meta(st, "summary", {})
        header = {"tool": TOOL_NAME, "tool_version": TOOL_VERSION, "case": _meta(st, "case", {}).get("name"),
                  "case_number": _meta(st, "case", {}).get("case_number"), "request": _meta(st, "request"),
                  "plan_sha256": _meta(st, "plan_sha256"), "timezone": self.o.get("timezone"),
                  "columns": M.KEYS,
                  "note": "One row per planned entry and per file written by the app-data renderers. Times in UTC "
                          "(ISO-8601) and in the export time zone. Overwritten deleted files are manifest-only "
                          "rows: their content is not exported."}
        mw = M.ManifestWriter(root, header)
        vols = {r["n"]: r["name"] for r in st.execute("SELECT n, name FROM volumes")}
        last = 0
        stats = {"exported": 0, "bytes": 0, "manifest_only": 0, "skipped": 0, "failed": 0, "mismatch": 0,
                 "verified": 0}
        skipped: dict[str, int] = {}
        failed: list[str] = []
        while True:
            rows = st.execute("SELECT e.*, r.result, r.out_sha256, r.out_md5, r.bytes AS rbytes, r.verified, r.note, "
                              "r.volume FROM entries e LEFT JOIN results r ON r.seq=e.seq WHERE e.seq > ? ORDER BY "
                              "e.seq LIMIT 2000", (last,)).fetchall()
            if not rows:
                break
            last = rows[-1]["seq"]
            for r in rows:
                e = dict(r)
                rr = None
                if r["result"] is not None:
                    rr = {"result": r["result"], "out_sha256": r["out_sha256"], "out_md5": r["out_md5"],
                          "bytes": r["rbytes"], "verified": r["verified"], "note": r["note"],
                          "volume_name": vols.get(r["volume"])}
                mw.add(M.entry_row(e, rr, self.tz))
                if e["kind"] == "file":
                    if r["result"] == "exported":
                        stats["exported"] += 1
                        stats["bytes"] += r["rbytes"] or 0
                        v = r["verified"] or ""
                        if v.startswith("MISMATCH"):
                            stats["mismatch"] += 1
                        elif v.startswith("verified"):
                            stats["verified"] += 1
                    elif r["result"] == "failed":
                        stats["failed"] += 1
                        failed.append(f"{e['vpath']}: {r['note']}")
                    else:
                        key = "manifest_only" if (e["status"] == "manifest_only" or r["result"] == "manifest only") \
                            else "skipped"
                        stats[key] += 1
                        from .plan import _reason_key
                        rk = _reason_key(r["note"] if r["result"] == "manifest only" and r["note"] else e["reason"])
                        skipped[rk] = skipped.get(rk, 0) + 1
                if e["kind"] in ("app_data", "db_records"):
                    for x in st.execute("SELECT * FROM extra_files WHERE seq=? ORDER BY n", (e["seq"],)):
                        xd = dict(x)
                        xd["volume_name"] = vols.get(x["volume"])
                        mw.add(M.extra_row(xd))
                        if (x["verified"] or "").startswith("MISMATCH"):
                            stats["mismatch"] += 1
            self.progress(phase="manifest")
        mres = mw.close([("Case", header["case"] or ""), ("Tool", f"{TOOL_NAME} {TOOL_VERSION}"),
                         ("Mode", self.req["mode"]), ("Title", self.req["title"]),
                         ("Plan SHA-256", header["plan_sha256"] or ""), ("Time zone", self.o.get("timezone"))])
        volumes = [{"name": r["name"], "bytes": r["bytes"], "sha256": r["sha256"], "members": r["members"]}
                   for r in st.execute("SELECT * FROM volumes ORDER BY n")]
        started = _meta(st, "started_at")
        finished = time.time()
        counts = self._counts()
        results = {"manifest_sha256": mres["manifest_sha256"], "manifest_json_sha256": mres["manifest_json_sha256"],
                   "files_written": stats["exported"], "bytes_written": stats["bytes"],
                   "verified": stats["verified"], "hash_mismatch": stats["mismatch"], "failed": stats["failed"],
                   "errors": failed[:500], "manifest_only": stats["manifest_only"], "skipped_count": stats["skipped"],
                   "skipped": [{"reason": k, "count": v} for k, v in sorted(skipped.items(), key=lambda x: -x[1])],
                   "started_at": started, "finished_at": finished, "dest": root, "job_id": self.job_id,
                   "counts": counts, "volumes": volumes, "timezone": self.o.get("timezone"),
                   "examiner": self.actor, "tool_version": TOOL_VERSION}
        for k in list(_meta_keys(st)):
            if k.startswith("render_"):
                seq = int(k.split("_")[1])
                kind = st.execute("SELECT kind FROM entries WHERE seq=?", (seq,)).fetchone()
                results["app_data" if kind and kind[0] == "app_data" else "deleted_db"] = _meta(st, k)
        # summary PDF (renderer)
        pdf = None
        if self.o.get("summary_pdf", True):
            try:
                from .renderers import summary_pdf
                plan = {**summary, "request": _meta(st, "request"), "counts": {
                    c: {"export": v["files"], "manifest_only": v["manifest_only"], "skip": v["skipped"]}
                    for c, v in (summary.get("by_category") or {}).items()}}
                pdf = summary_pdf(plan, results, os.path.join(root, "export_summary.pdf"), case=self.case,
                                  generated_at=finished, actor=self.actor, title=self.req["title"],
                                  tz=self.o.get("timezone"))
                self.log(f"summary PDF written, SHA-256 {pdf.get('sha256')}")
            except ImportError:
                self.log("summary PDF not written: renderer not available", "warn")
            except Exception as ex:  # noqa: BLE001
                self.log(f"summary PDF failed: {type(ex).__name__}: {ex}", "warn")
        self.log(f"finished: {stats['exported']:,} files ({stats['bytes']:,} bytes) exported, "
                 f"{stats['manifest_only']:,} manifest-only, {stats['skipped']:,} skipped, {stats['failed']:,} failed, "
                 f"{stats['mismatch']:,} hash mismatches; manifest.csv SHA-256 {mres['manifest_sha256']}")
        st.commit()
        info = _meta(st, "case", {})
        hdr = [f"{TOOL_NAME} {TOOL_VERSION} - data export log", f"Title: {self.req['title']}",
               f"Case: {info.get('name')}  ({info.get('path')})", f"Examiner: {self.actor or '(not set)'}",
               f"Mode: {self.req['mode']}", f"Export root: {root}",
               f"Jobs: first {_meta(st, 'first_job_id')}, this {self.job_id}",
               f"Request: {json.dumps(_meta(st, 'request'), sort_keys=True)}",
               f"Plan SHA-256: {_meta(st, 'plan_sha256')}",
               f"manifest.csv SHA-256: {mres['manifest_sha256']}",
               f"manifest.json SHA-256: {mres['manifest_json_sha256']}",
               f"manifest.xlsx SHA-256: {mres.get('manifest_xlsx_sha256')}",
               f"export_summary.pdf SHA-256: {(pdf or {}).get('sha256')}"] + \
              [f"ZIP volume {v['name']}: {v['bytes']:,} bytes, SHA-256 {v['sha256']}" for v in volumes]
        M.write_log(os.path.join(root, "export_log.txt"), hdr,
                    [(r["at"], r["level"], r["msg"]) for r in st.execute("SELECT at, level, msg FROM log ORDER BY id")])
        st.close()
        self.st = None
        _rm(os.path.join(root, STATE))
        shutil.rmtree(os.path.join(root, STAGING), ignore_errors=True)
        result = {"export_root": root, "history_id": self.history_id, **{k: results[k] for k in (
            "manifest_sha256", "manifest_json_sha256", "files_written", "bytes_written", "verified", "hash_mismatch",
            "failed", "manifest_only", "skipped_count", "volumes")}, "summary_pdf_sha256": (pdf or {}).get("sha256"),
                  "bytes_done": self.bytes_done, "bytes_total": self.bytes_total}
        msg = (f"Exported {stats['exported']:,} files" + (f"; {stats['failed']:,} failed" if stats["failed"] else "")
               + (f"; {stats['mismatch']:,} HASH MISMATCHES" if stats["mismatch"] else ""))
        self.case.job_update(self.job_id, status="done", phase="done", result=result, finished_at=finished,
                             message=msg, done=self.total, total=self.total)
        self._history(status="done", files=stats["exported"], bytes=stats["bytes"],
                      manifest_only=stats["manifest_only"], skipped=stats["skipped"], failed=stats["failed"],
                      mismatches=stats["mismatch"], counts=json.dumps(counts), manifest_sha256=mres["manifest_sha256"],
                      manifest_json_sha256=mres["manifest_json_sha256"], volumes=json.dumps(volumes),
                      finished_at=finished, message=msg)
        self.case.audit("data_export.done", actor=self.actor, target=root,
                        detail={"job_id": self.job_id, "history_id": self.history_id, "mode": self.req["mode"],
                                "manifest_sha256": mres["manifest_sha256"],
                                "manifest_json_sha256": mres["manifest_json_sha256"],
                                "summary_pdf_sha256": (pdf or {}).get("sha256"), "files": stats["exported"],
                                "bytes": stats["bytes"], "manifest_only": stats["manifest_only"],
                                "skipped": stats["skipped"], "failed": stats["failed"],
                                "hash_mismatches": stats["mismatch"], "volumes": volumes,
                                "plan_sha256": _meta_safe(header)})
        self.case.db.commit()

    def _fail(self, exc: BaseException):
        try:
            if self.zw is not None:
                self.zw.abort()
                self.zw = None
            if self.st is not None:
                self.log(f"stopped: {type(exc).__name__}: {exc}", "error" if not isinstance(exc, Cancelled) else "info")
                self.st.commit()
            case = self.case
            if case is None:
                return
            try:
                case.db.rollback()
            except Exception:  # noqa: BLE001
                pass
            now = time.time()
            res = {"export_root": self.root, "history_id": self.history_id, "bytes_done": self.bytes_done,
                   "bytes_total": self.bytes_total, "resumable": bool(self.root and os.path.isfile(
                       os.path.join(self.root, STATE)))}
            if isinstance(exc, Cancelled):
                case.job_update(self.job_id, phase="cancelled", message="Cancelled by user - can be resumed",
                                finished_at=now, result=res)
                self._history(status="cancelled", message="Cancelled by user", finished_at=now)
                case.audit("data_export.cancelled", actor=self.actor, target=self.root,
                           detail={"job_id": self.job_id, "history_id": self.history_id, "done": self.done,
                                   "bytes_done": self.bytes_done})
            else:
                msg = f"{type(exc).__name__}: {exc}"[:2000]
                if not isinstance(exc, ExportError):
                    traceback.print_exc()
                case.job_update(self.job_id, status="failed", message=msg, finished_at=now, result=res)
                self._history(status="failed", message=msg, finished_at=now)
                case.audit("data_export.failed", actor=self.actor, target=self.root,
                           detail={"job_id": self.job_id, "history_id": self.history_id, "error": msg})
            case.db.commit()
        except Exception:  # noqa: BLE001
            traceback.print_exc()


def _has(con, table: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _meta_keys(st):
    return [r[0] for r in st.execute("SELECT k FROM meta")]


def _meta_safe(header: dict):
    return header.get("plan_sha256")


def _rm(p: str):
    try:
        os.remove(long_path(p))
    except OSError:
        pass


def run_job(case_path: str, job_id: int, req: dict, actor: str | None, root: str | None = None,
            history_id: int | None = None):
    Exporter(case_path, job_id, req, actor, root=root, history_id=history_id).run()


__all__ = ["run_job", "Exporter", "ExportError", "check_dest", "export_root_for", "ROOT_RESERVED", "APP_DATA_DIRS"]
