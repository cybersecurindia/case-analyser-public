"""Phase 2 of two-phase processing ("deep processing"; analyser/ingest/speed.py).

jobs.kind='ingest', params.deep={deferred, phase1_job_id}. Re-analyses the items recorded in deep_items with the
evidence's full options (OCR, full document text) from the case store / source / image locator - the same machinery
as "Re-process an evidence source" (ReprocessIngestor) but restricted to those items and without adding
reprocess_history to their metadata (the result must equal a single-phase run) - then re-runs finalise (dedup,
threads, near-duplicates, keyword lists, feature hooks incl. transcription and translation, which phase 1 skipped).

Resumable: an item leaves deep_items in the same transaction that writes its new results; a stopped phase 2 is
re-queued with resume_deep() and continues with the items still pending.
"""
from __future__ import annotations

import json
import os
import time
import traceback

from . import speed
from .job import Cancelled, Ingestor, log
from .reprocess import ReprocessIngestor, _jl


class DeepIngestor(ReprocessIngestor):
    def __init__(self, case, job_id: int, params: dict | None = None):
        super().__init__(case, job_id, params=params)
        self.dp = self.params.get("deep") or {}
        self.deferred = self.dp.get("deferred") or {}
        self.scope = "deep"

    # ------------------------------------------------------------------ select
    def select_all(self):
        db = self.db
        rows = db.execute(
            "SELECT i.id, i.parent_id, i.vpath, i.name, i.ext, i.status, i.status_detail, i.is_dir, i.is_container, "
            "i.archive_depth, i.sha256, i.stored, i.family_id, i.size, i.category, i.meta FROM deep_items d "
            "JOIN items i ON i.id=d.item_id WHERE d.evidence_id=? AND d.reason IN ('ocr','full_text') "
            "AND d.outcome IS NULL ORDER BY i.id", (self.ev_id,)).fetchall()
        self.total = len(rows)
        jobs = []
        for r in rows:
            self.done += 1
            self.progress()
            nat = self._native(r)
            job = self._task(r, nat) if nat is not None else None
            if job is None:
                self.c["unavailable"] += 1
                self._rhistory(r["id"], note="native not available (not stored, source unreachable)")
                continue
            self.c["selected"] += 1
            jobs.append(job)
        self.pending.extend(jobs)
        self.note(f"ev{self.ev_id} phase 2: {len(jobs)} items to re-analyse with OCR / full text"
                  + (f", {self.c['unavailable']} without an available native" if self.c["unavailable"] else ""))
        self.progress(force=True, message=f"{len(jobs)} items for deep processing")
        self.commit(force=True)

    def _rhistory(self, iid: int, note: str | None = None, changes: dict | None = None):
        """No reprocess_history in the item metadata (the case must equal a single-phase run): the outcome is kept
        in deep_items instead (row removed = done)."""
        if note:
            self.db.execute("UPDATE deep_items SET outcome=? WHERE item_id=?", (note[:500], iid))
        else:
            self.db.execute("DELETE FROM deep_items WHERE item_id=?", (iid,))
        self.touched.add(iid)

    # --------------------------------------------------------------------- run
    def run(self):
        db = self.db
        st = db.execute("SELECT status FROM jobs WHERE id=?", (self.job_id,)).fetchone()[0]
        if st == "cancelled":
            speed.set_state(db, self.ev_id, "cancelled")
            self.case.job_update(self.job_id, commit=True, finished_at=time.time(), message="Cancelled by user")
            return
        self.case.job_update(self.job_id, commit=False, status="running", pid=os.getpid(),
                             started_at=time.time(), message=None, finished_at=None)
        speed.set_state(db, self.ev_id, "running", deep_job_id=self.job_id)
        self.case.audit("ingest.phase2.start", actor=self.actor, target=f"ev{self.ev_id}",
                        detail={"job_id": self.job_id, "deferred": self.deferred})
        db.commit()
        self.note(f"ev{self.ev_id} phase 2 (deep processing): {', '.join(k for k, v in self.deferred.items() if v is True) or '-'}")
        try:
            counts = self.execute(finalise_case=True)
            carve_job = self._queue_carving()
            db.execute("DELETE FROM deep_items WHERE evidence_id=? AND reason='transcription'", (self.ev_id,))
            left = db.execute("SELECT COUNT(*) FROM deep_items WHERE evidence_id=?", (self.ev_id,)).fetchone()[0]
            Ingestor.finish_evidence(self, self.ev_status_before)
            speed.set_state(db, self.ev_id, "done",
                            note=(f"{left} item(s) could not be deep-processed (see deep_items.outcome)" if left
                                  else "complete"))
            elapsed = time.monotonic() - self._started
            self.phase_seconds[self.phase] = round(time.monotonic() - self._phase_t0, 2)
            detail = {"job_id": self.job_id, "deferred": self.deferred, "not_processed": left,
                      "carve_job_id": carve_job, **{k: counts[k] for k in ("selected", "reanalysed", "failed",
                                                                           "unavailable", "hash_mismatch")}}
            self.case.audit("ingest.phase2.done", actor=self.actor, target=f"ev{self.ev_id}", detail=detail)
            msg = (f"Deep processing of evidence #{self.ev_id}: {counts['reanalysed']} items re-analysed"
                   + (f", {left} could not be processed" if left else ""))
            self.note(f"ev{self.ev_id} {msg}")
            proc_s = self.phase_seconds.get("process") or 0
            job_result = {"evidence_id": self.ev_id, "deep": detail, "items": self.n_items_total,
                          "errors": self.n_errors, "seconds": round(elapsed, 2), "bytes_processed": self.bytes_done,
                          "warnings": self.n_warn, "phases": dict(self.phase_seconds),
                          "items_per_sec": round(counts["reanalysed"] / proc_s, 2) if proc_s > 0 else None,
                          "live": False, "log": list(self.log_tail), "two_phase": {"phase": 2},
                          **(self.finalise_stats or {})}
            speed.before_done(self, job_result)
            cur = db.execute("UPDATE jobs SET status='done', phase='done', finished_at=?, done=?, message=?, result=? "
                             "WHERE id=? AND status='running'",
                             (time.time(), self.total, msg, json.dumps(job_result, default=str), self.job_id))
            if cur.rowcount == 0:
                raise Cancelled()
            db.commit()
        except Cancelled:
            self._shutdown_pool(kill=True)
            db.rollback()
            speed.set_state(db, self.ev_id, "cancelled")
            self.case.job_update(self.job_id, commit=False, finished_at=time.time(),
                                 message="Deep processing stopped by user (items already processed are kept; "
                                         "resume continues with the rest)", result=self.live_status(final=True))
            self.case.audit("ingest.phase2.cancelled", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": self.job_id, "done": self.done})
            db.commit()
        except BaseException as e:
            self._shutdown_pool(kill=True)
            try:
                db.rollback()
            except Exception:  # noqa: BLE001
                pass
            tb = traceback.format_exc()
            speed.set_state(db, self.ev_id, "failed", note=f"{type(e).__name__}: {e}"[:500])
            self.case.job_update(self.job_id, commit=False, status="failed", finished_at=time.time(),
                                 message=f"Deep processing failed: {type(e).__name__}: {e}"[:2000],
                                 result={"error": f"{type(e).__name__}: {e}", "traceback": tb[-4000:],
                                         "live": False, "log": list(self.log_tail)})
            self.case.audit("ingest.phase2.failed", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": self.job_id, "error": f"{type(e).__name__}: {e}"})
            db.commit()
            log(f"ev{self.ev_id} phase 2 FAILED: {type(e).__name__}: {e}")
            if not isinstance(e, Exception):
                raise

    def _queue_carving(self) -> int | None:
        """Profile full_carve: carving was held back in phase 1 -> queue the on-demand carve job (once)."""
        if not self.deferred.get("carve"):
            return None
        db = self.db
        try:
            r = db.execute("SELECT notes FROM evidence_image WHERE evidence_id=?", (self.ev_id,)).fetchone()
            notes = _jl(r[0], {}) if r else {}
            if ((notes or {}).get("carve") or {}).get("status") == "complete":
                return None     # carving already ran in phase 1 (carve_ingest without the defer hook)
            from .carve_ingest import CARVE_PARAM
            cur = db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest', 'queued', ?)",
                             (json.dumps({"evidence_id": self.ev_id, "actor": self.actor, CARVE_PARAM: True,
                                          "carve_options": {}, "two_phase": True}),))
            self.case.audit("image.carve.request", actor=self.actor, target=f"ev{self.ev_id}",
                            detail={"job_id": cur.lastrowid, "trigger": "two-phase processing (phase 2)"})
            return cur.lastrowid
        except Exception as e:  # noqa: BLE001 - report; the examiner can start carving from the evidence page
            self.note(f"carving not queued: {type(e).__name__}: {e}", "warn")
            return None


def resume_deep(case, ev_id: int, actor: str | None) -> int:
    """Re-queue phase 2 of an evidence whose deep processing stopped (failed / cancelled / interrupted)."""
    db = case.db
    r = db.execute("SELECT status, deferred FROM deep_state WHERE evidence_id=?", (ev_id,)).fetchone()
    if r is None:
        raise ValueError(f"evidence {ev_id} was not processed in two phases")
    if r[0] in ("phase1",):
        raise RuntimeError("phase 1 has not finished yet")
    busy = db.execute("SELECT id FROM jobs WHERE kind='ingest' AND status IN ('queued','running') AND "
                      "json_extract(params, '$.evidence_id')=?", (ev_id,)).fetchone()
    if busy:
        raise RuntimeError(f"processing of evidence {ev_id} is queued or running (job {busy[0]})")
    db.execute("UPDATE deep_items SET outcome=NULL WHERE evidence_id=?", (ev_id,))
    deferred = _jl(r[1], {}) or {}
    cur = db.execute("INSERT INTO jobs(kind, status, params) VALUES ('ingest', 'queued', ?)",
                     (json.dumps({"evidence_id": ev_id, "actor": actor, "deep": {"deferred": deferred,
                                                                                 "resume": True}}),))
    speed.set_state(db, ev_id, "pending", deep_job_id=cur.lastrowid)
    case.audit("ingest.phase2.resume", actor=actor, target=f"ev{ev_id}", detail={"job_id": cur.lastrowid})
    db.commit()
    return cur.lastrowid
