"""Ingest orchestration (parent process = the single DB writer).

add_evidence() registers an evidence folder + job. run_job() performs
scan -> process (worker pool) -> finalise and records progress in `jobs`.
"""
from __future__ import annotations

import collections
import concurrent.futures as cf
import json
import multiprocessing
import os
import shutil
import sys
import tempfile
import time
import traceback
from concurrent.futures.process import BrokenProcessPool

from analyser.core.case import Case

from .options import (ARCHIVE_KINDS, DOC_CONTAINER_KINDS, STORE_KINDS, file_ext, fs_path,
                      normalise_options)
from .worker import placeholder_typeinfo, process_task

COMMIT_EVERY_N = 500
COMMIT_EVERY_S = 1.0
# The writer gap (WRITER_GAP_S) after a commit lets short API writes in; taking it after EVERY commit cost ~45 % of a
# 1M-file walk. It is now taken at most once per GAP_EVERY_S, so API writers still get a window every second while
# commits (progress visibility, cancel checks, crash-safe batches) stay as frequent as before.
GAP_EVERY_S = 1.0
PROGRESS_EVERY_S = 0.5
LOG_EVERY_S = 2.0
PARENT_SPILL_AT = 512 * 1024 * 1024   # pending inline child bytes held by the parent
# After each commit the writer stays off the DB for a moment so that short API writes
# (cancel, tags, keyword lists) waiting in SQLite's busy handler (which polls every
# <=100 ms) are not starved. In the process phase results keep being collected meanwhile.
WRITER_GAP_S = 0.15
# Live progress for the MIRA Process UI (written into jobs.result at the progress cadence while running).
LOG_TAIL = 50              # rolling log lines kept in jobs.result["log"]
RATE_WINDOW_S = 10.0       # items/sec is measured over this sliding window
TAIL_PROGRESS_EVERY_S = 10.0  # periodic progress lines kept in the tail
ITEM_WARN_PRINT_MAX = 1000  # per-item warnings echoed to the job log file (the tail keeps the latest)


class Cancelled(Exception):
    pass


from .reingest import ReingestRefused  # noqa: E402 - re-queued ingest refused (examiner annotations present)


def log(msg: str):
    try:
        print(f"[ingest {time.strftime('%H:%M:%S')}] {msg}", flush=True)
    except Exception:
        pass


# ======================================================================
# public API
# ======================================================================
def add_evidence(case: Case, path: str, label: str, custodian: str | None, options: dict | None,
                 actor: str | None, kind: str | None = None) -> tuple[int, int]:
    """Insert evidence row (status 'queued') + root item + jobs row; commit; return (evidence_id, job_id).
    kind='image' (or options.kind='image') registers a disk image (analyser/ingest/image_ingest.py)."""
    if (options or {}).get("targeted_modules"):   # targeted processing: unknown module ids -> ValueError (400)
        from .targeted import validate
        validate(options)
    if (kind or (options or {}).get("kind")) == "image":
        from .image_ingest import add_image_evidence
        ev_id, job_id = add_image_evidence(case, path, label, custodian, options, actor)
        try:   # fast fingerprint for the duplicate-source check (analyser/ingest/reprocess.py)
            from .reprocess import image_fingerprint, record_fingerprint
            record_fingerprint(case.db, ev_id, image_fingerprint(path, options))
            case.db.commit()
        except Exception as e:  # noqa: BLE001 - never block adding evidence over a fingerprint
            log(f"ev{ev_id}: image fingerprint not recorded: {type(e).__name__}: {e}")
        return ev_id, job_id
    from . import file_evidence as FE
    k = kind or (options or {}).get("kind")
    backup = FE.mobile_folder_of(path) if k != "file" else None   # iTunes/Finder or Huawei backup folder
    if backup is not None:
        path = backup
    elif k == "file" or os.path.isfile(fs_path(path)):
        # a single file (mobile extraction: UFDR, CLBX, UFD/UFDX, ADB backup, file-system ZIP/TAR ...)
        return FE.add_file_evidence(case, path, label, custodian, options, actor)
    if not os.path.isdir(fs_path(path)):
        raise FileNotFoundError(f"Evidence folder not found: {path}")
    opts = dict(options or {})
    if backup is not None:
        hw = FE.backup_folder_of(backup) is None
        opts["mobile_source"] = {"container": "huawei_backup_folder" if hw else "itunes_folder",
                                 "platform": "android" if hw else "ios",
                                 "label": "Huawei / Honor backup folder" if hw else "iTunes / Finder backup folder"}
    db = case.db
    cust_id = case.custodian_id(custodian)
    now = time.time()
    cur = db.execute(
        "INSERT INTO evidence(label, source_root, custodian_id, added_at, added_by, status, options) "
        "VALUES (?,?,?,?,?, 'queued', ?)",
        (label or os.path.basename(os.path.abspath(path)), os.path.abspath(path), cust_id, now, actor,
         json.dumps(opts)))
    ev_id = cur.lastrowid
    db.execute(
        "INSERT INTO items(evidence_id, parent_id, family_id, custodian_id, vpath, name, ext, is_dir, "
        "is_container, archive_depth, category, status) VALUES (?, NULL, NULL, ?, ?, ?, '', 1, 1, 0, 'Folder', 'ok')",
        (ev_id, cust_id, f"ev{ev_id}:/", label or os.path.basename(os.path.abspath(path))))
    if backup is not None:
        FE.mark_mobile_backup_folder(case, ev_id, backup, opts.get("passwords"))
    case.audit("evidence.add", actor=actor, target=f"ev{ev_id}",
               detail={"path": os.path.abspath(path), "label": label, "custodian": custodian, "options": opts})
    cur = db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest', 'queued', ?)",
                     (json.dumps({"evidence_id": ev_id, "actor": actor}),))
    job_id = cur.lastrowid
    db.commit()
    return ev_id, job_id


def run_job(case_path: str, job_id: int) -> None:
    """Run an ingest job, then keep draining this case's queue of waiting ingest jobs.

    Evidence added while an ingest is running stays 'queued' (the API does not start a second
    writer); the running process claims and runs it next, so a batch of sources is processed
    end to end even if the MIRA Process window is closed."""
    if not _claim(case_path, job_id, allow_running=True):
        return
    if _job_kind(case_path, job_id) == "image_verify":   # parallel image verification: never drains the queue
        from .image_ingest import run_verify
        run_verify(case_path, job_id)
        return
    _run_one(case_path, job_id)
    while True:
        nxt = _next_queued(case_path)
        if nxt is None:
            return
        if _claim(case_path, nxt):
            _run_one(case_path, nxt)


def _claim(case_path: str, job_id: int, allow_running: bool = False) -> bool:
    """Atomically mark a queued job as owned by this process (pid). False if someone else has it."""
    case = Case(case_path)
    try:
        row = case.db.execute("SELECT status, pid FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            return False
        # The API records the pid of the process it spawned; on Windows a venv python.exe is a launcher
        # whose child runs the job, so the parent pid also counts as "ours".
        mine = (os.getpid(), os.getppid())
        if row["status"] == "queued":
            cur = case.db.execute(
                "UPDATE jobs SET pid=? WHERE id=? AND status='queued' AND (pid IS NULL OR pid IN (?, ?))",
                (os.getpid(), job_id, *mine))
            case.db.commit()
            return cur.rowcount == 1
        return allow_running and row["status"] == "running" and (row["pid"] is None or row["pid"] in mine)
    finally:
        case.close()


def _job_kind(case_path: str, job_id: int) -> str | None:
    case = Case(case_path)
    try:
        r = case.db.execute("SELECT kind FROM jobs WHERE id=?", (job_id,)).fetchone()
        return r[0] if r else None
    finally:
        case.close()


def _next_queued(case_path: str) -> int | None:
    case = Case(case_path)
    try:
        r = case.db.execute(
            "SELECT id FROM jobs WHERE kind='ingest' AND status='queued' AND pid IS NULL ORDER BY id LIMIT 1").fetchone()
        return r[0] if r else None
    finally:
        case.close()


def _run_one(case_path: str, job_id: int) -> None:
    case = Case(case_path)
    ing = None
    try:
        row = case.db.execute("SELECT params FROM jobs WHERE id=?", (job_id,)).fetchone()
        params = (json.loads(row[0] or "{}") or {}) if row is not None else {}
        if params.get("deep") is not None:   # phase 2 of two-phase processing (analyser/ingest/deep.py)
            from .deep import DeepIngestor
            ing = DeepIngestor(case, job_id)
        elif params.get("reparse") is not None:
            from .reprocess import ReparseRunner  # re-run newer parsers on stored natives (analyser/ingest/reprocess.py)
            ing = ReparseRunner(case, job_id)
        elif params.get("reprocess") is not None:
            from .reprocess import ReprocessIngestor  # re-process an evidence source from the case store
            ing = ReprocessIngestor(case, job_id)
        elif params.get("targeted_upgrade") is not None:
            from .targeted import upgrade_ingestor   # "Process fully" after targeted processing (targeted.py)
            ing = upgrade_ingestor(case, job_id)
        elif params.get("retry"):
            from .retry import RetryIngestor  # "Retry with new settings" (analyser/ingest/retry.py)
            ing = RetryIngestor(case, job_id)
        else:
            from .image_ingest import ImageIngestor, is_image_evidence
            ev_id = (json.loads(row[0] or "{}") or {}).get("evidence_id") if row is not None else None
            ing = (ImageIngestor if ev_id is not None and is_image_evidence(case.db, int(ev_id)) else Ingestor)(
                case, job_id)
        ing.run()
    finally:
        if ing is not None:
            ing.cleanup()
        try:
            case.write_manifest()
        except Exception:
            pass
        case.close()


# ======================================================================
# implementation
# ======================================================================
class Ingestor:
    def __init__(self, case: Case, job_id: int, params: dict | None = None):
        self.case = case
        self.db = case.db
        self.cas = case.cas
        self.job_id = job_id
        row = self.db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise ValueError(f"job {job_id} not found")
        # params: override for passes run inside another job (analyser/ingest/reprocess.py ReparseRunner)
        self.params = dict(params) if params is not None else json.loads(row["params"] or "{}")
        self.ev_id = int(self.params["evidence_id"])
        self.actor = self.params.get("actor")
        ev = self.db.execute("SELECT * FROM evidence WHERE id=?", (self.ev_id,)).fetchone()
        if ev is None:
            raise ValueError(f"evidence {self.ev_id} not found")
        self.ev = ev
        self.opts = normalise_options(json.loads(ev["options"] or "{}"))
        self.source_root = ev["source_root"]
        self.custodian_id = ev["custodian_id"]
        self.tmp_dir = os.path.join(case.path, "tmp", f"ingest-{job_id}")
        root = self.db.execute("SELECT id FROM items WHERE vpath=?", (f"ev{self.ev_id}:/",)).fetchone()
        self.root_id = root[0] if root else None
        # progress state
        self.phase = None
        self.done = 0
        self.total = 0
        self._last_progress = 0.0
        self._last_commit = time.monotonic()
        self._last_log = 0.0
        self._last_tail_progress = 0.0
        self._uncommitted = 0
        self._async_gap = False
        self._quiet_until = 0.0
        self._started = time.monotonic()
        self._phase_t0 = self._started
        # live progress (jobs.result while running; see live_status())
        self.log_tail: collections.deque = collections.deque(maxlen=LOG_TAIL)
        self._rate_samples: collections.deque = collections.deque()
        self._current: str | None = None
        self._inflight: dict | None = None
        self.phase_seconds: dict[str, float] = {}
        self.bytes_done = 0          # bytes of every processed item (incl. nested members)
        self.bytes_real_done = 0     # bytes of processed top-level files (compare with bytes_real)
        self.n_warn = 0
        # processing state
        self.next_tid = 1
        self.pending: collections.deque = collections.deque()
        self.retry: collections.deque = collections.deque()
        self.pending_inline = 0
        self.budget_left: dict[int, int] = {}
        self.entity_cache: dict[tuple[str, str], int] = {}
        self.first_item_id = None
        self.n_items = 0
        self.n_errors = 0
        self.bytes_real = 0
        # "new items only" (options.mode='new_only'): content already in the case is not added again
        self.new_only = self.opts.get("mode") == "new_only"
        self.n_present = 0
        self.present_bytes = 0
        self._fp = None           # source fingerprint accumulated during the scan (reprocess.FolderFingerprint)
        self._reingest = None     # confirmed re-ingest keeping annotated items (analyser/ingest/reingest.py)
        self.targeted = None      # targeted processing selector (analyser/ingest/targeted.py; option targeted_modules)
        try:
            from .targeted import attach as _tgt_attach
            self.targeted = _tgt_attach(self)
        except Exception as e:  # noqa: BLE001 - a broken module registry must not break full processing
            if (self.opts or {}).get("targeted_modules"):
                raise RuntimeError(f"targeted processing could not be set up: {type(e).__name__}: {e}") from e
        _speed_call("attach", self)   # profiler + two-phase option overlay (analyser/ingest/speed.py)

    # ------------------------------------------------------------ plumbing
    def commit(self, force: bool = False):
        now = time.monotonic()
        if force or self._uncommitted >= getattr(self, "commit_every_n", COMMIT_EVERY_N) or \
                now - self._last_commit >= getattr(self, "commit_every_s", COMMIT_EVERY_S):
            self.db.commit()
            self._uncommitted = 0
            self.check_cancel()
            if time.monotonic() - getattr(self, "_last_gap", 0.0) >= GAP_EVERY_S:
                if self._async_gap:
                    self._quiet_until = time.monotonic() + WRITER_GAP_S
                    self._last_gap = time.monotonic()
                elif not force:
                    time.sleep(WRITER_GAP_S)
                    self._last_gap = time.monotonic()
            self._last_commit = time.monotonic()

    def check_cancel(self):
        st = self.db.execute("SELECT status FROM jobs WHERE id=?", (self.job_id,)).fetchone()
        if st and st[0] == "cancelled":
            raise Cancelled()

    def progress(self, force: bool = False, message: str | None = None):
        now = time.monotonic()
        if force or now - self._last_log >= LOG_EVERY_S:
            self._last_log = now
            rate = self.done / max(now - self._phase_t0, 1e-6)
            line = (f"ev{self.ev_id} {self.phase}: {self.done}/{self.total} ({rate:.0f}/s)"
                    + (f" - {message}" if message else ""))
            log(line)
            if force or now - self._last_tail_progress >= TAIL_PROGRESS_EVERY_S:
                self._last_tail_progress = now
                self.note(line, echo=False)
        if force or now - self._last_progress >= PROGRESS_EVERY_S:
            self._last_progress = now
            fields = {"phase": self.phase, "done": self.done, "total": self.total,
                      "result": self.live_status(now)}
            if message is not None:
                fields["message"] = message
            self.case.job_update(self.job_id, commit=False, **fields)
            self._uncommitted += 1

    def set_phase(self, phase: str):
        now = time.monotonic()
        if self.phase:
            self.phase_seconds[self.phase] = round(now - self._phase_t0, 2)
        self.phase = phase
        self.done = 0
        self.total = 0
        self._phase_t0 = now
        self._rate_samples.clear()
        self._current = None
        self.note(f"ev{self.ev_id} phase {phase}")
        self.case.job_update(self.job_id, commit=True, phase=phase, done=0, total=0, result=self.live_status(now))

    # ------------------------------------------------------- live progress
    def note(self, msg: str, level: str = "info", echo: bool = True):
        """Log a line to stdout (job log file) and keep it in the rolling tail shown by the UI."""
        self.log_tail.append({"t": round(time.time(), 2), "level": level, "msg": msg})
        if echo:
            log(msg)

    def item_warning(self, status: str, vpath: str, detail=None):
        """Record a problem item (encrypted/corrupt/limit/unsupported/error) in the live log tail."""
        self.n_warn += 1
        msg = f"{status}: {vpath}" + (f" \u2014 {str(detail)[:240]}" if detail else "")
        self.note(msg, "error" if status in ("error", "corrupt") else "warn",
                  echo=self.n_warn <= ITEM_WARN_PRINT_MAX)
        if self.n_warn == ITEM_WARN_PRINT_MAX:
            log("further per-item warnings are not written to this log file")

    def _current_item(self, now: float) -> tuple[str | None, float | None]:
        inf = self._inflight
        if inf:
            try:  # oldest task still in flight = what the pool is (still) working on
                job = next(iter(inf.values()))
                t = job["meta"].get("t_submit")
                return job["meta"]["vpath"], (round(now - t, 1) if t else None)
            except (StopIteration, RuntimeError, KeyError):
                pass
        return self._current, None

    def live_status(self, now: float | None = None, final: bool = False) -> dict:
        """Cheap progress snapshot for jobs.result: current item, rates, bytes, log tail."""
        now = time.monotonic() if now is None else now
        s = self._rate_samples
        s.append((now, self.done))
        while len(s) > 2 and now - s[0][0] > RATE_WINDOW_S:
            s.popleft()
        span = now - s[0][0]
        phase_secs = max(now - self._phase_t0, 1e-6)
        avg = self.done / phase_secs
        rate = (self.done - s[0][1]) / span if span >= 1.0 else avg
        cur, cur_secs = (None, None) if final else self._current_item(now)
        return {"live": not final, "phase": self.phase, "phase_seconds": round(phase_secs, 2),
                "elapsed": round(now - self._started, 2), "items_per_sec": round(max(rate, 0.0), 2),
                "avg_items_per_sec": round(avg, 2), "current": cur, "current_secs": cur_secs,
                "bytes_done": self.bytes_done, "bytes_real_done": self.bytes_real_done,
                "bytes_total": self.bytes_real, "items": self.n_items, "errors": self.n_errors,
                "warnings": self.n_warn, "phases": dict(self.phase_seconds), "log": list(self.log_tail)}

    # ------------------------------------------------------------------ run
    def run(self):
        db = self.db
        st = db.execute("SELECT status FROM jobs WHERE id=?", (self.job_id,)).fetchone()[0]
        if st == "cancelled":
            log(f"job {self.job_id} was cancelled before it started")
            db.execute("UPDATE evidence SET status='failed' WHERE id=? AND status='queued'", (self.ev_id,))
            self.case.job_update(self.job_id, commit=True, finished_at=time.time(), message="Cancelled by user")
            return
        self.case.job_update(self.job_id, commit=False, status="running", pid=os.getpid(),
                             started_at=time.time(), message=None, finished_at=None)
        db.execute("UPDATE evidence SET status='running' WHERE id=?", (self.ev_id,))
        self.case.audit("ingest.start", actor=self.actor, target=f"ev{self.ev_id}",
                        detail={"job_id": self.job_id, "source_root": self.source_root,
                                "options": {k: (len(v) if k == "bitlocker_keys" else v) for k, v in self.opts.items()}})
        db.commit()
        self.note(f"ev{self.ev_id} '{self.ev['label']}' from {self.source_root} "
                  f"(workers={self.opts['workers']}, store_natives={self.opts['store_natives']})")
        try:
            self.check_source()
            os.makedirs(self.tmp_dir, exist_ok=True)
            self.prepare()
            self.set_phase("scan")
            self.scan()
            _speed_call("after_scan", self)   # processing-time estimate (analyser/ingest/speed.py)
            self.set_phase("process")
            self.process()
            if self._reingest is not None:   # kept annotated items / records not produced again -> superseded
                self.reingest_stats = self._reingest.finish()
            self.set_phase("finalise")
            # the source manifest hash is fixed once processing ends; record it before the feature hooks
            # (hash matching, automation) so findings created there carry it in their provenance
            self.finish_evidence("running")
            self.commit(force=True)
            from .finalise import finalise
            stats = finalise(self)
            self.finish_evidence("done")
            elapsed = time.monotonic() - self._started
            self.phase_seconds[self.phase] = round(time.monotonic() - self._phase_t0, 2)
            result = {"evidence_id": self.ev_id, "items": self.n_items_total, "errors": self.n_errors,
                      "seconds": round(elapsed, 2), **stats}
            if self.new_only:
                n_ap, b_ap = db.execute("SELECT COUNT(*), COALESCE(SUM(size),0) FROM evidence_already_present "
                                        "WHERE evidence_id=?", (self.ev_id,)).fetchone()
                result["mode"] = "new_only"
                result["already_present"] = n_ap
                result["already_present_bytes"] = b_ap
                self.note(f"ev{self.ev_id} new items only: {n_ap} file(s) already present in the case were not "
                          f"added again", echo=False)
            try:
                from .reprocess import note_ingest_parsers
                note_ingest_parsers(self.case, self.ev_id)
            except Exception:  # noqa: BLE001
                pass
            self.case.audit("ingest.done", actor=self.actor, target=f"ev{self.ev_id}", detail=result)
            self.note(f"ev{self.ev_id} done: {self.n_items_total} items in {elapsed:.1f}s", echo=False)
            proc_s = self.phase_seconds.get("process") or 0
            job_result = {**result, "bytes": self.bytes_real, "bytes_processed": self.bytes_done,
                          "warnings": self.n_warn, "phases": dict(self.phase_seconds),
                          "items_per_sec": round(self.n_items / proc_s, 2) if proc_s > 0 else None,
                          "live": False, "log": list(self.log_tail)}
            if getattr(self, "scan_totals", None):   # per-category scan totals (image ingest, scan_totals.py)
                job_result["scan_totals"] = self.scan_totals
            _speed_call("before_done", self, job_result)   # per-stage profile, estimate vs actual (speed.py)
            cur = db.execute(
                "UPDATE jobs SET status='done', phase='done', finished_at=?, done=?, message=?, result=? "
                "WHERE id=? AND status='running'",
                (time.time(), self.total, f"{self.n_items_total} items in {elapsed:.1f}s", json.dumps(job_result),
                 self.job_id))
            if cur.rowcount == 0:  # cancelled at the very last moment
                raise Cancelled()
            db.commit()
            log(f"ev{self.ev_id} done: {self.n_items_total} items in {elapsed:.1f}s")
            _speed_call("after_phase1", self)   # two-phase: queue the deep-processing job (speed.py)
        except ReingestRefused as e:
            # re-queued ingest of an evidence whose items carry examiner annotations, not confirmed: nothing was
            # deleted; the evidence keeps its earlier results (analyser/ingest/reingest.py)
            db.rollback()
            from .reingest import status_after_refusal
            db.execute("UPDATE evidence SET status=? WHERE id=?", (status_after_refusal(db, self.ev_id), self.ev_id))
            self.note(f"ev{self.ev_id} re-ingest refused: {e}", "warn", echo=False)
            self.case.job_update(self.job_id, commit=False, status="failed", phase="refused", finished_at=time.time(),
                                 message=str(e)[:2000], result={"refused": True, "annotations": e.counts,
                                                                "live": False, "log": list(self.log_tail)})
            self.case.audit("ingest.reingest.refused", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": self.job_id, "annotations": e.counts})
            db.commit()
            log(f"ev{self.ev_id} re-ingest refused (examiner annotations present)")
        except Cancelled:
            self._shutdown_pool(kill=True)
            db.rollback()
            db.execute("UPDATE evidence SET status='failed' WHERE id=?", (self.ev_id,))
            self.note(f"ev{self.ev_id} cancelled by user", "warn", echo=False)
            self.case.job_update(self.job_id, commit=False, finished_at=time.time(), message="Cancelled by user",
                                 result=self.live_status(final=True))
            self.case.audit("ingest.cancelled", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": self.job_id, "done": self.done})
            db.commit()
            log(f"ev{self.ev_id} cancelled")
        except BaseException as e:
            self._shutdown_pool(kill=True)
            try:
                db.rollback()
            except Exception:
                pass
            tb = traceback.format_exc()
            summary = " | ".join(l.strip() for l in traceback.format_exception(e)[-4:])[-1000:]
            db.execute("UPDATE evidence SET status='failed' WHERE id=?", (self.ev_id,))
            self.case.job_update(self.job_id, commit=False, status="failed", finished_at=time.time(),
                                 message=f"{type(e).__name__}: {e} [{summary}]"[:2000],
                                 result={"error": f"{type(e).__name__}: {e}", "traceback": tb[-4000:],
                                         "live": False, "log": list(self.log_tail)})
            self.case.audit("ingest.failed", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": self.job_id, "error": f"{type(e).__name__}: {e}"})
            db.commit()
            log(f"ev{self.ev_id} FAILED: {type(e).__name__}: {e}")
            if not isinstance(e, Exception):
                raise

    def cleanup(self):
        self._shutdown_pool(kill=True)
        os.environ.pop("ANALYSER_CUSTOM_ARTIFACTS", None)
        shutil.rmtree(self.tmp_dir, ignore_errors=True)
        try:
            parent = os.path.dirname(self.tmp_dir)
            if os.path.isdir(parent) and not os.listdir(parent):
                os.rmdir(parent)
        except OSError:
            pass

    @property
    def is_file_source(self) -> bool:
        """Single-file evidence (analyser/ingest/file_evidence.py): the source root is one file."""
        return (self.opts.get("kind") == "file")

    def check_source(self):
        if self.is_file_source:
            if not os.path.isfile(fs_path(self.source_root)):
                raise FileNotFoundError(f"Evidence file not found: {self.source_root}")
            return
        if not os.path.isdir(fs_path(self.source_root)):
            raise FileNotFoundError(f"Evidence folder not found: {self.source_root}")

    def prepare(self):
        """Before the scan (disk images override this to resume instead of purging)."""
        self.purge_previous()

    def purge_previous(self):
        """A re-run of an interrupted or finished job starts over: remove items from the earlier attempt with their
        derived rows (FOREIGN-KEY safe). Examiner annotations are never deleted: without confirmation the job is
        refused (ReingestRefused), with it the annotated items are kept and reused (analyser/ingest/reingest.py)."""
        from .reingest import purge
        purge(self)

    def _insert_root(self):
        cur = self.db.execute(
            "INSERT INTO items(evidence_id, custodian_id, vpath, name, ext, is_dir, is_container, archive_depth, "
            "category, status) VALUES (?,?,?,?, '', 1, 1, 0, 'Folder', 'ok')",
            (self.ev_id, self.custodian_id, f"ev{self.ev_id}:/", self.ev["label"]))
        self.root_id = cur.lastrowid

    # ------------------------------------------------------------- items
    def insert_item(self, parent_id, vpath, name, *, is_dir=0, is_container=0, depth=0, size=None,
                    category=None, ctime=None, mtime=None, atime=None, status="ok", detail=None,
                    family_id=None, mime=None, ext=None, ext_mismatch=0) -> int:
        if self._reingest is not None and vpath in self._reingest.kept:   # kept annotated item: same id
            iid = self._reingest.reuse(vpath, {
                "parent_id": parent_id, "family_id": family_id, "custodian_id": self.custodian_id, "name": name,
                "ext": file_ext(name) if ext is None else ext, "is_dir": is_dir, "is_container": is_container,
                "archive_depth": depth, "size": size, "mime": mime, "category": category,
                "ext_mismatch": ext_mismatch, "ctime": ctime, "mtime": mtime, "atime": atime, "status": status,
                "status_detail": detail})
            if iid is not None:
                self._uncommitted += 1
                self.n_items += 1
                self.first_item_id = iid if self.first_item_id is None else min(self.first_item_id, iid)
                return iid
        cur = self.db.execute(
            "INSERT INTO items(evidence_id, parent_id, family_id, custodian_id, vpath, name, ext, is_dir, "
            "is_container, archive_depth, size, mime, category, ext_mismatch, ctime, mtime, atime, status, status_detail) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.ev_id, parent_id, family_id, self.custodian_id, vpath, name,
             file_ext(name) if ext is None else ext, is_dir, is_container, depth, size, mime, category,
             ext_mismatch, ctime, mtime, atime, status, detail))
        self._uncommitted += 1
        self.n_items += 1
        if self.first_item_id is None:
            self.first_item_id = cur.lastrowid
        return cur.lastrowid

    # ------------------------------------------------------------------ scan
    def _scan_file(self):
        """Single-file evidence: the file (+ the files a UFD / UFDX descriptor names beside it) as top-level items,
        paths relative to the file's folder (analyser/ingest/file_evidence.py)."""
        from . import file_evidence as FE
        from .reprocess import FolderFingerprint, record_fingerprint
        self._fp = FolderFingerprint()
        self.real_tasks = []
        ev = self.ev_id
        src = FE.evidence_source(self.db, ev) or {}
        try:
            files = FE.acquisition_files(self.source_root, src.get("container") or FE.detect_kind(self.source_root)[0])
        except Exception as e:  # noqa: BLE001 - a damaged descriptor: still process the file itself
            self.note(f"ev{ev}: descriptor not read ({type(e).__name__}: {e}); processing the file only", "warn")
            files = FE.acquisition_files(self.source_root, None)
        folders: dict[str, int] = {"": self.root_id}
        for f in files:
            if f.get("missing"):
                self.note(f"ev{ev}: {f.get('role')} named by the descriptor not found beside it: {f.get('ref')}",
                          "warn")
                continue
            if not f.get("rel") or f.get("outside"):
                continue          # outside the descriptor's folder: expanded by the descriptor itself
            parts = f["rel"].split("/")
            for i in range(1, len(parts)):
                d = "/".join(parts[:i])
                if d not in folders:
                    folders[d] = self.insert_item(folders["/".join(parts[:i - 1])], f"ev{ev}:/{d}", parts[i - 1],
                                                  is_dir=1, is_container=1, category="Folder", ext="")
            pid = folders["/".join(parts[:-1])]
            p = fs_path(f["path"])
            st = os.stat(p)
            vpath = f"ev{ev}:/{f['rel']}"
            iid = self.insert_item(pid, vpath, parts[-1], size=st.st_size, mtime=st.st_mtime, atime=st.st_atime,
                                   ctime=_birth(st))
            self.real_tasks.append((iid, p, parts[-1], vpath))
            self.bytes_real += st.st_size
            self._fp.add(f["rel"], st.st_size, st.st_mtime)
            self.done += 1
            self.total = self.done
        fp = self._fp.result()
        fp["kind"] = "file"
        try:
            record_fingerprint(self.db, ev, fp)
        except Exception:  # noqa: BLE001
            pass
        if self.new_only:
            self.db.execute("DELETE FROM evidence_already_present WHERE evidence_id=?", (ev,))
        self.note(f"ev{ev} single-file evidence: {len(self.real_tasks)} file(s), {self.bytes_real} bytes", echo=False)
        self.progress(force=True, message=f"{len(self.real_tasks)} files found")
        self.commit(force=True)

    def scan(self):
        if self.is_file_source:
            return self._scan_file()
        root_fs = fs_path(self.source_root)
        ev = self.ev_id
        stack = [(root_fs, "", self.root_id)]
        try:
            from .reprocess import FolderFingerprint
            self._fp = FolderFingerprint()
        except Exception:  # noqa: BLE001
            self._fp = None
        self.real_tasks: list[tuple[int, str, str, str]] = []  # (item_id, fs path, name, vpath)
        while stack:
            dpath, rel, pid = stack.pop()
            self._current = f"ev{ev}:/{rel}"
            try:
                with os.scandir(dpath) as it:
                    entries = sorted(it, key=lambda e: e.name.lower())
            except OSError as e:
                self.db.execute("UPDATE items SET status='error', status_detail=? WHERE id=?",
                                (f"cannot list folder: {type(e).__name__}: {e}", pid))
                self.n_errors += 1
                self.item_warning("error", self._current, f"cannot list folder: {type(e).__name__}: {e}")
                continue
            subdirs = []
            for e in entries:
                name = e.name
                erel = f"{rel}/{name}" if rel else name
                vpath = f"ev{ev}:/{erel}"
                try:
                    is_link = e.is_symlink() or (getattr(e, "is_junction", None) and e.is_junction())
                    if is_link:
                        try:
                            target = os.readlink(e.path)
                        except OSError:
                            target = "?"
                        st = e.stat(follow_symlinks=False)
                        self.insert_item(pid, vpath, name, size=0, category="Unknown",
                                         mtime=st.st_mtime, atime=st.st_atime, ctime=_birth(st),
                                         status="unsupported", detail=f"symbolic link / junction -> {target} (not followed)")
                    elif e.is_dir(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        iid = self.insert_item(pid, vpath, name, is_dir=1, is_container=1, category="Folder",
                                               mtime=st.st_mtime, atime=st.st_atime, ctime=_birth(st), ext="")
                        subdirs.append((e.path, erel, iid))
                    elif e.is_file(follow_symlinks=False):
                        st = e.stat(follow_symlinks=False)
                        iid = self.insert_item(pid, vpath, name, size=st.st_size, mtime=st.st_mtime,
                                               atime=st.st_atime, ctime=_birth(st))
                        self.real_tasks.append((iid, e.path, name, vpath))
                        self.bytes_real += st.st_size
                        if self._fp is not None:
                            self._fp.add(erel, st.st_size, st.st_mtime)
                    else:
                        self.insert_item(pid, vpath, name, category="Unknown", status="unsupported",
                                         detail="special file (device/pipe/socket)")
                except OSError as ex:
                    self.n_errors += 1
                    try:
                        self.insert_item(pid, vpath, name, category="Unknown", status="error",
                                         detail=f"{type(ex).__name__}: {ex}")
                    except Exception:
                        pass
                self.done += 1
                self.total = self.done
                self.progress()
                self.commit()
            stack.extend(reversed(subdirs))
        self.note(f"ev{self.ev_id} scan: {len(self.real_tasks)} files, {self.bytes_real} bytes", echo=False)
        if self._fp is not None:
            try:
                from .reprocess import record_fingerprint
                record_fingerprint(self.db, self.ev_id, self._fp.result())
            except Exception as e:  # noqa: BLE001 - the fingerprint is a convenience, never fail the ingest
                self.note(f"source fingerprint not recorded: {type(e).__name__}: {e}", "warn")
        if self.new_only:
            self.db.execute("DELETE FROM evidence_already_present WHERE evidence_id=?", (self.ev_id,))
            self.note(f"ev{self.ev_id}: new items only - files whose content (SHA-256) is already in the case "
                      "are recorded as 'already present' and not added again")
        self.progress(force=True, message=f"{len(self.real_tasks)} files found")
        self.commit(force=True)

    # --------------------------------------------------------------- process
    def _new_task(self, item_id, name, vpath, depth, *, path=None, data=None, real=False, top_id=None,
                  fam_ctx=None, tmp=None) -> dict:
        tid = self.next_tid
        self.next_tid += 1
        top = top_id if top_id is not None else item_id
        if top not in self.budget_left:
            self.budget_left[top] = self.opts["max_expand_bytes"]
        task = {"tid": tid, "item_id": item_id, "name": name, "path": path, "data": data, "depth": depth,
                "budget": self.budget_left[top], "opts": self.opts, "tmp_dir": self.tmp_dir}
        task["logical_path"] = vpath.split(":", 1)[1] if vpath and vpath.startswith("ev") and ":" in vpath else vpath
        meta = {"vpath": vpath, "real": real, "top": top, "fam_ctx": fam_ctx, "tmp": tmp, "attempts": 0}
        return {"task": task, "meta": meta}

    def _link_sidecars(self, jobs: list, from_db: bool = False) -> None:
        """SQLite -wal / -journal siblings travel with their database's task (analyser/extract/sqlite_sidecars.py)."""
        try:
            from analyser.extract.sqlite_sidecars import link_from_db, link_jobs
            link_jobs(jobs, self.tmp_dir)
            if from_db:
                link_from_db(jobs, self.db, self.cas, self.ev_id)
        except Exception as e:  # noqa: BLE001 - the databases are still analysed without their sidecars
            self.note(f"SQLite sidecars not linked: {type(e).__name__}: {e}", "warn")

    def _export_custom_bundle(self):
        """Enabled custom artifact definitions run inside analyse() in the workers (analyser/extract/custom/hook.py):
        export them and point ANALYSER_CUSTOM_ARTIFACTS at the bundle before the pool starts (spawned workers inherit
        the environment). No enabled definitions -> the variable is removed (no stale bundle of another case)."""
        env = "ANALYSER_CUSTOM_ARTIFACTS"
        bundle = None
        try:
            from analyser.features.custom_artifacts import export_active_bundle
            bundle = export_active_bundle(self.case.path)
        except Exception as e:  # noqa: BLE001 - definitions are still applied by the finalise hook
            self.note(f"custom artifact definitions not exported to the workers: {type(e).__name__}: {e}", "warn")
        if bundle:
            os.environ[env] = bundle
        else:
            os.environ.pop(env, None)
        return bundle

    def process(self):
        if self.targeted is not None:   # targeted processing: audit + only matching / container files (targeted.py)
            from .targeted import announce, filter_real_tasks
            announce(self)
            self.real_tasks = filter_real_tasks(self, self.real_tasks)
        self._export_custom_bundle()
        for iid, p, name, vpath in self.real_tasks:
            self.pending.append(self._new_task(iid, name, vpath, 0, path=p, real=True))
        self._link_sidecars(list(self.pending), from_db=True)
        if self.opts["workers"] > 0:   # likely-slow files first, so no straggler ends the phase (speed.py)
            _speed_call("schedule", self)
        if self.opts.get("mobile_apps") is not None:   # selective mobile decoding: recorded in the audit trail
            from .options import decoders_limited_text
            self.case.audit("ingest.mobile_decoders_limited", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": self.job_id, "mobile_apps": self.opts["mobile_apps"],
                                    "text": decoders_limited_text(self.opts)})
        self.total = len(self.pending)
        self.real_tasks = []
        workers = self.opts["workers"]
        self.executor = None
        if workers <= 0:
            while self.pending:
                job = self.pending.popleft()
                job["task"]["budget"] = self.budget_left[job["meta"]["top"]]
                self._current = job["meta"]["vpath"]
                self.handle(job, process_task(job["task"]))
                self.commit()
            self.progress(force=True)
            self.commit(force=True)
            return
        max_inflight = max(4 * workers, 8)
        self._make_pool(workers)
        self._async_gap = True
        backlog: list[tuple[dict, dict]] = []
        inflight: dict[cf.Future, dict] = {}
        self._inflight = inflight
        last_completion = time.monotonic()
        stall = float(self.opts.get("task_timeout") or 900)
        while self.pending or self.retry or inflight or backlog:
            # submit (crash-retried tasks run alone so a bad file cannot take others down)
            if self.retry:
                if not inflight:
                    job = self.retry.popleft()
                    inflight[self._submit(job)] = job
            else:
                while self.pending and len(inflight) < max_inflight:
                    job = self.pending.popleft()
                    inflight[self._submit(job)] = job
            done = set()
            if not inflight and backlog:
                time.sleep(max(0.0, min(self._quiet_until - time.monotonic(), WRITER_GAP_S)))
            if inflight:
                done, _ = cf.wait(list(inflight), timeout=0.05 if backlog else 0.25,
                                  return_when=cf.FIRST_COMPLETED)
            broken = False
            for f in done:
                job = inflight.pop(f)
                try:
                    res = f.result()
                except BrokenProcessPool:
                    broken = True
                    self._requeue_crashed(job)
                    continue
                except Exception as e:
                    res = {"tid": job["task"]["tid"], "item_id": job["task"]["item_id"],
                           "error": f"{type(e).__name__}: {e}", "children": []}
                if job["task"].get("data") is not None:
                    self.pending_inline -= len(job["task"]["data"])
                backlog.append((job, res))
                last_completion = time.monotonic()
            if not done and inflight and time.monotonic() - last_completion > stall:
                self.note(f"no worker progress for {stall:.0f}s; restarting pool", "warn")
                self._shutdown_pool(kill=True)
                broken = True
                last_completion = time.monotonic()
            if broken:
                for f, job in list(inflight.items()):
                    self._requeue_crashed(job)
                inflight.clear()
                self._shutdown_pool(kill=True)
                self._make_pool(workers)
            if backlog and time.monotonic() >= self._quiet_until:
                for job, res in backlog:
                    self.handle(job, res)
                backlog.clear()
                self.progress()
                self.commit()
        self._async_gap = False
        self._inflight = None
        self._shutdown_pool()
        self.progress(force=True)
        self.commit(force=True)

    def _make_pool(self, workers):
        ctx = multiprocessing.get_context("spawn")
        self.executor = cf.ProcessPoolExecutor(max_workers=workers, mp_context=ctx)

    def _shutdown_pool(self, kill: bool = False):
        ex = getattr(self, "executor", None)
        if ex is None:
            return
        self.executor = None
        if kill:
            procs = list((getattr(ex, "_processes", None) or {}).values())
            ex.shutdown(wait=False, cancel_futures=True)
            for p in procs:
                try:
                    p.terminate()
                except Exception:
                    pass
            for p in procs:
                try:
                    p.join(timeout=5)
                except Exception:
                    pass
        else:
            ex.shutdown(wait=True)

    def _submit(self, job) -> cf.Future:
        job["task"]["budget"] = self.budget_left[job["meta"]["top"]]
        job["meta"]["t_submit"] = time.monotonic()
        return self.executor.submit(process_task, job["task"])

    def _requeue_crashed(self, job):
        job["meta"]["attempts"] += 1
        if job["meta"]["attempts"] >= 2:
            if job["task"].get("data") is not None:
                self.pending_inline -= len(job["task"]["data"])
            self.handle(job, {"tid": job["task"]["tid"], "item_id": job["task"]["item_id"], "children": [],
                              "error": "worker process crashed or timed out while processing this item"})
        else:
            self.retry.append(job)

    # -------------------------------------------------------------- results
    def handle(self, job: dict, res: dict):
        task, meta = job["task"], job["meta"]
        iid = task["item_id"]
        db = self.db
        self.done += 1
        try:
            if res.get("sha256") is None:
                self.n_errors += 1
                self.item_warning("error", meta["vpath"], res.get("error") or "processing failed")
                db.execute("UPDATE items SET status='error', status_detail=?, category=COALESCE(category,'Unknown') "
                           "WHERE id=?", (str(res.get("error") or "processing failed")[:1000], iid))
                db.execute("INSERT OR REPLACE INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)",
                           (iid, task["name"], "", ""))
                return
            if (self.new_only and not meta.get("existing") and not meta.get("listed")
                    and not (self._reingest is not None and iid in self._reingest.reused)):
                ex = self._already_present(res["sha256"])
                if ex is not None:
                    self._skip_present(job, res, ex)
                    return
            ti = res.get("ti") or {}
            an = res.get("an") or {}
            kind = ti.get("container")
            children = res.get("children") or []
            # ---- status
            an_status = an.get("status")
            if an_status == "ok":
                an_status = None
            status = res.get("container_status") or an_status or ("error" if res.get("error") else "ok")
            detail = (res.get("container_detail") if res.get("container_status") else
                      an.get("status_detail") if an_status else res.get("error"))
            cx = meta.get("child_extra") or {}
            if cx.get("status") and status == "ok":   # e.g. stored hash mismatch of a logical-image member
                status, detail = cx["status"], cx.get("detail")
            if status == "error":
                self.n_errors += 1
            if status != "ok":
                self.item_warning(status, meta["vpath"], detail)
            size = res.get("size") or 0
            self.bytes_done += size
            if meta["real"]:
                self.bytes_real_done += size
            category = ti.get("category") or "Unknown"
            if getattr(self, "prof", None) is not None:   # per-stage profiling (analyser/ingest/speed.py)
                self.prof.item(task["name"], res.get("secs"), size)
            if status == "encrypted" and category == "Unknown":
                category = "Encrypted"
            if kind in ARCHIVE_KINDS or kind in STORE_KINDS:
                is_container = 1
            elif kind in DOC_CONTAINER_KINDS:
                is_container = 1 if children else 0
            else:
                is_container = 0
            vol_of = (an.get("meta") or {}).get("rar_volume_of")
            if vol_of and not children:
                # continuation volume of a multi-volume RAR: its content is expanded via the first volume
                is_container = 0
                if not detail:
                    detail = f"Continuation volume — contents are listed under the first volume ({vol_of})"
            # ---- family
            if meta["fam_ctx"] is not None:
                fam = meta["fam_ctx"]
            elif kind in ARCHIVE_KINDS or kind in STORE_KINDS:
                fam = None
            else:
                fam = iid
            ext = file_ext(task["name"])
            # ---- natives
            stored = 0
            sha = res["sha256"]
            if meta["real"] and task.get("locator") is not None:   # item inside a disk image
                from .image_ingest import store_native
                stored = store_native(self, task, res, sha, ext)
            elif meta["real"]:
                if self.opts["store_natives"]:
                    self.cas.put_file(task["path"], sha, ext)
                    stored = 1
            else:
                if task.get("data") is not None:
                    self.cas.put_bytes(task["data"], sha, ext)
                    stored = 1
                elif task.get("path"):
                    self.cas.put_file(task["path"], sha, ext)
                    stored = 1
            if meta.get("tmp"):
                _rm(meta["tmp"])
            thumb_sha = None
            if an.get("thumb"):
                thumb_sha = self.cas.put_bytes(an["thumb"], ext="jpg")
            text = an.get("text") or ""
            imeta = an.get("meta") or {}
            if cx.get("meta"):
                imeta = {**imeta, **cx["meta"]}
            pic_fp = imeta.pop("_picture_fp", None) if isinstance(imeta, dict) else None
            if pic_fp:      # perceptual fingerprint computed by the worker (analyser/features/pictures.py)
                try:
                    from analyser.features.pictures import store_fingerprint
                    store_fingerprint(db, iid, pic_fp, "native")
                except Exception:  # noqa: BLE001 - never fail an item over a derived fingerprint
                    pass
            meta_json = json.dumps(imeta, default=str, ensure_ascii=False) if imeta else None
            db.execute(
                "UPDATE items SET family_id=?, is_container=?, size=?, mime=?, category=?, ext_mismatch=?, "
                "doc_time=?, md5=?, sha1=?, sha256=?, stored=?, thumb_sha256=?, status=?, status_detail=?, "
                "text_len=?, simhash=?, lang=?, meta=? WHERE id=?",
                (fam, is_container, res["size"], ti.get("mime"), category, 1 if ti.get("ext_mismatch") else 0,
                 an.get("doc_time"), res["md5"], res["sha1"], sha, stored, thumb_sha, status,
                 (str(detail)[:1000] if detail else None), len(text), an.get("simhash"), an.get("lang"),
                 meta_json, iid))
            db.execute("INSERT OR REPLACE INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)",
                       (iid, task["name"], text, flatten(imeta)))
            self._write_email(iid, an.get("email"), children)
            self._write_artifacts_comms(iid, an.get("artifacts") or [], an.get("comms") or [])
            self._write_entities(iid, an.get("entities") or [])
            # ---- budget + children
            if res.get("expanded"):
                self.budget_left[meta["top"]] -= res["expanded"]
            if children:
                child_ctx = fam  # None for plain archives/stores outside a family
                self._add_children(iid, meta, task, children, child_ctx)
        finally:
            task["data"] = None
            self._uncommitted += 1
            if meta.get("sidecar_tmps"):
                from analyser.extract.sqlite_sidecars import cleanup_job
                cleanup_job(job)

    # ------------------------------------------------------- new items only
    def _already_present(self, sha: str) -> int | None:
        """id of an item of ANOTHER evidence with this content, or None."""
        r = self.db.execute("SELECT id FROM items WHERE sha256=? AND evidence_id<>? AND is_dir=0 ORDER BY id LIMIT 1",
                            (sha, self.ev_id)).fetchone()
        return r[0] if r else None

    def _skip_present(self, job: dict, res: dict, existing_id: int):
        """Record the object as 'already present' (not an item) and drop its placeholder row."""
        task, meta = job["task"], job["meta"]
        iid = task["item_id"]
        db = self.db
        size = res.get("size") or 0
        db.execute("INSERT OR REPLACE INTO evidence_already_present(evidence_id, vpath, name, size, sha256, "
                   "archive_depth, existing_item_id, recorded_at) VALUES (?,?,?,?,?,?,?,?)",
                   (self.ev_id, meta["vpath"], task["name"], size, res["sha256"], task["depth"], existing_id,
                    time.time()))
        for sql in ("DELETE FROM fts_items WHERE rowid=?", "DELETE FROM items WHERE id=?"):
            db.execute(sql, (iid,))
        try:
            db.execute("DELETE FROM fs_meta WHERE item_id=?", (iid,))
        except Exception:  # noqa: BLE001 - table exists only with disk-image support
            pass
        self.n_items -= 1
        self.n_present += 1
        self.present_bytes += size
        self.bytes_done += size
        if meta["real"]:
            self.bytes_real_done += size
        if meta.get("tmp"):
            _rm(meta["tmp"])
        for ch in res.get("children") or []:
            if ch.get("tmp"):
                _rm(ch["tmp"])
        res.pop("native", None)

    def _write_email(self, iid, em, children):
        if not em:
            return
        cols = ("message_id", "in_reply_to", "refs", "subject", "from_addr", "from_name", "to_addrs",
                "cc_addrs", "bcc_addrs", "sent_at", "attachment_count", "msg_hash")
        vals = []
        for c in cols:
            v = em.get(c)
            if c == "attachment_count" and v is None:
                v = len(children)
            if isinstance(v, (list, tuple)):
                v = json.dumps(list(v)) if c != "refs" else " ".join(map(str, v))
            elif isinstance(v, dict):
                v = json.dumps(v)
            vals.append(v)
        self.db.execute(f"INSERT OR REPLACE INTO emails(item_id, {', '.join(cols)}) VALUES (?{', ?' * len(cols)})",
                        (iid, *vals))

    def _write_artifacts_comms(self, iid, arts, comms):
        db = self.db
        ids = []
        ri = self._reingest if self._reingest is not None and iid in self._reingest.reused else None
        for a in arts:
            data = a.get("data") or {}
            aid = ri.match_artifact(iid, (a.get("type") or "unknown", a.get("locator"), a.get("title"), a.get("ts"))) \
                if ri is not None else None
            if aid is not None:   # annotated record of a kept item produced again: same id (re-ingest)
                db.execute("UPDATE artifacts SET category=?, data=? WHERE id=?",
                           (a.get("category") or "Unknown", json.dumps(data, default=str, ensure_ascii=False), aid))
                db.execute("INSERT OR REPLACE INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)",
                           (aid, a.get("title") or "", flatten(data)))
                ids.append(aid)
                continue
            cur = db.execute("INSERT INTO artifacts(item_id, type, category, ts, title, data, locator) "
                             "VALUES (?,?,?,?,?,?,?)",
                             (iid, a.get("type") or "unknown", a.get("category") or "Unknown", a.get("ts"),
                              a.get("title"), json.dumps(data, default=str, ensure_ascii=False), a.get("locator")))
            aid = cur.lastrowid
            ids.append(aid)
            db.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (?,?,?)",
                       (aid, a.get("title") or "", flatten(data)))
        rows = []
        for c in comms:
            ai = c.get("artifact_index")
            aid = ids[ai] if isinstance(ai, int) and 0 <= ai < len(ids) else None
            if not c.get("sender") or not c.get("recipient"):
                continue
            rows.append((iid, aid, c.get("channel") or "email", c["sender"], c["recipient"], c.get("ts")))
        if rows:
            db.executemany("INSERT INTO comms(item_id, artifact_id, channel, sender, recipient, ts) "
                           "VALUES (?,?,?,?,?,?)", rows)

    def _write_entities(self, iid, ents):
        if not ents:
            return
        db = self.db
        rows = {}
        for e in ents:
            t, v = e.get("type"), e.get("value")
            if not t or v is None:
                continue
            key = (t, str(v))
            eid = self.entity_cache.get(key)
            if eid is None:
                db.execute("INSERT OR IGNORE INTO entities(type, value, display) VALUES (?,?,?)",
                           (t, str(v), e.get("display") or str(v)))
                eid = db.execute("SELECT id FROM entities WHERE type=? AND value=?", key).fetchone()[0]
                if len(self.entity_cache) > 500_000:
                    self.entity_cache.clear()
                self.entity_cache[key] = eid
            rows[eid] = rows.get(eid, 0) + int(e.get("count") or 1)
        db.executemany("INSERT OR REPLACE INTO entity_hits(entity_id, item_id, count) VALUES (?,?,?)",
                       [(eid, iid, n) for eid, n in rows.items()])

    def _add_children(self, cid, meta, task, children, child_ctx):
        depth = task["depth"] + 1
        base = meta["vpath"] + "!/"
        dirs: dict[str, int] = {}
        used: set[str] = set()
        new_jobs = []
        for ch in children:
            member = ch["member"]
            parent_id = cid
            if "/" in member:
                parts = member.split("/")[:-1]
                acc = ""
                for p in parts:
                    acc = f"{acc}/{p}" if acc else p
                    if acc not in dirs:
                        dirs[acc] = self.insert_item(parent_id, base + acc, p, is_dir=1, is_container=1,
                                                     depth=depth, category="Folder", family_id=child_ctx, ext="")
                        used.add(acc)
                    parent_id = dirs[acc]
            if ch.get("is_dir"):   # explicit folder of a logical image (AD1/L01): times, attributes, empty folders
                if member not in dirs and member not in used:
                    dirs[member] = self.insert_item(parent_id, base + member, member.rsplit("/", 1)[-1], is_dir=1,
                                                    is_container=1, depth=depth, category="Folder",
                                                    family_id=child_ctx, ext="", ctime=ch.get("ctime"),
                                                    mtime=ch.get("mtime"), atime=ch.get("atime"))
                    used.add(member)
                    if ch.get("meta"):
                        self.db.execute("UPDATE items SET meta=? WHERE id=?",
                                        (json.dumps(ch["meta"], default=str, ensure_ascii=False), dirs[member]))
                continue
            m = member
            n = 2
            while m in used or m in dirs:
                root, dot, ext = member.rpartition(".")
                m = f"{root} ({n}).{ext}" if dot and "/" not in ext else f"{member} ({n})"
                n += 1
            used.add(m)
            name = m.rsplit("/", 1)[-1]
            vpath = base + m
            if ch.get("status"):
                self.item_warning(ch["status"], vpath, ch.get("detail"))
                ti = placeholder_typeinfo(name)
                cat = "Encrypted" if ch["status"] == "encrypted" else (ti.get("category") or "Unknown")
                kid = self.insert_item(parent_id, vpath, name, depth=depth, size=ch.get("size"), mtime=ch.get("mtime"),
                                       category=cat, mime=ti.get("mime"), status=ch["status"],
                                       detail=(ch.get("detail") or "")[:1000], family_id=child_ctx,
                                       ctime=ch.get("ctime"), atime=ch.get("atime"))
                self.db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,?)",
                                (kid, name, "", ""))
                if ch.get("meta"):   # member metadata recorded by the container (logical images)
                    self.db.execute("UPDATE items SET meta=? WHERE id=?",
                                    (json.dumps(ch["meta"], default=str, ensure_ascii=False), kid))
                continue
            kid = self.insert_item(parent_id, vpath, name, depth=depth, size=ch.get("size"), mtime=ch.get("mtime"),
                                   family_id=child_ctx, ctime=ch.get("ctime"), atime=ch.get("atime"))
            if self.targeted is not None:   # targeted processing: non-matching members hashed + listed only
                from .targeted import list_member
                if list_member(self, kid, task["item_id"], vpath, name, ch):
                    continue
            data, tmp = ch.get("data"), ch.get("tmp")
            if data is not None and self.pending_inline + len(data) > PARENT_SPILL_AT:
                fd, tmp = tempfile.mkstemp(prefix="p-", suffix=".bin", dir=self.tmp_dir)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(data)
                data = None
            if data is not None:
                self.pending_inline += len(data)
            job = self._new_task(kid, name, vpath, depth, path=tmp, data=data, top_id=meta["top"],
                                 fam_ctx=child_ctx, tmp=tmp)
            if ch.get("meta") or ch.get("content_status"):   # logical images: member metadata, stored-hash check
                job["meta"]["child_extra"] = {"meta": ch.get("meta"), "status": ch.get("content_status"),
                                              "detail": ch.get("content_detail")}
            new_jobs.append(job)
        self._link_sidecars(new_jobs)
        # depth-first: children go to the front so memory and temp space stay bounded
        self.pending.extendleft(reversed(new_jobs))
        self.total += len(new_jobs)

    # -------------------------------------------------------------- finish
    def finish_evidence(self, status: str):
        db = self.db
        n, = db.execute("SELECT COUNT(*) FROM items WHERE evidence_id=?", (self.ev_id,)).fetchone()
        tb, = db.execute("SELECT COALESCE(SUM(size),0) FROM items WHERE evidence_id=? AND archive_depth=0 "
                         "AND is_dir=0", (self.ev_id,)).fetchone()
        import hashlib
        h = hashlib.sha256()
        prefix = f"ev{self.ev_id}:/"
        for vp, size, sha in db.execute(
                "SELECT vpath, size, sha256 FROM items WHERE evidence_id=? AND archive_depth=0 AND is_dir=0 "
                "ORDER BY vpath", (self.ev_id,)):
            h.update(f"{vp[len(prefix):]}\t{size if size is not None else ''}\t{sha or ''}\n".encode("utf-8"))
        self.n_items_total = n
        db.execute("UPDATE evidence SET status=?, item_count=?, total_bytes=?, manifest_sha256=? WHERE id=?",
                   (status, n, tb, h.hexdigest(), self.ev_id))
        if status in ("running", "done"):
            try:   # acquisition hashes of a single-file evidence (analyser/ingest/file_evidence.py)
                from .file_evidence import record_hashes
                record_hashes(db, self.ev_id)
            except Exception as e:  # noqa: BLE001
                log(f"ev{self.ev_id}: acquisition hashes not recorded: {type(e).__name__}: {e}")


def _speed_call(fn: str, *args):
    """Processing-speed hooks (analyser/ingest/speed.py) never fail a run."""
    try:
        from . import speed
        return getattr(speed, fn)(*args)
    except Exception as e:  # noqa: BLE001
        log(f"speed.{fn}: {type(e).__name__}: {e}")
        return None


def _birth(st) -> float | None:
    b = getattr(st, "st_birthtime", None)
    return float(b) if b else float(st.st_ctime)


def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def flatten(obj, _out=None, _depth=0) -> str:
    """Flatten JSON-able values (not keys) into a space separated string for FTS."""
    out = [] if _out is None else _out
    if _depth > 8 or len(out) > 20000:
        return ""
    if isinstance(obj, dict):
        for v in obj.values():
            flatten(v, out, _depth + 1)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            flatten(v, out, _depth + 1)
    elif obj is None or isinstance(obj, bool):
        pass
    elif isinstance(obj, bytes):
        pass
    else:
        s = str(obj)
        if s:
            out.append(s[:2000])
    return " ".join(out) if _out is None else ""
