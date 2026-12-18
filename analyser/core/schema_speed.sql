-- Two-phase processing (analyser/ingest/speed.py, analyser/ingest/deep.py). Idempotent statements only.

-- Per evidence: state of the deferred (phase 2) work.
--   phase1   : phase 1 running (OCR, transcription, translation, carving held back)
--   pending  : phase 1 done, phase-2 job queued
--   running  : phase-2 job running
--   done     : phase 2 complete (the case equals a single-phase run)
--   failed / cancelled : phase 2 stopped; resume re-queues it for the items still pending
CREATE TABLE IF NOT EXISTS deep_state (
  evidence_id    INTEGER PRIMARY KEY REFERENCES evidence(id),
  status         TEXT NOT NULL,
  phase1_job_id  INTEGER,
  deep_job_id    INTEGER,
  deferred       TEXT,        -- JSON: which steps were deferred (ocr, ocr_images, full_text, transcribe, translate, carve)
  items_total    INTEGER,
  note           TEXT,
  updated_at     REAL
);

-- Items still waiting for phase-2 work (removed in the same transaction that writes their new results).
CREATE TABLE IF NOT EXISTS deep_items (
  item_id      INTEGER PRIMARY KEY,
  evidence_id  INTEGER NOT NULL,
  reason       TEXT NOT NULL,   -- ocr | full_text | transcription
  outcome      TEXT             -- set when the re-analysis could not be done (native unavailable, hash mismatch ...)
);
CREATE INDEX IF NOT EXISTS ix_deep_items_ev ON deep_items(evidence_id);
