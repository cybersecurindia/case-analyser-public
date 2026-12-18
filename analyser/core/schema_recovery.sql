-- Deleted-data recovery parity features (docs/validation/recovery-parity.md). Owner: volume-snapshot agent
-- (analyser/image/overwrite.py, analyser/image/metacarve.py, analyser/extract/sigstatus.py,
-- analyser/ingest/recovery_ingest.py, analyser/features/recovery.py). Idempotent statements only.

-- Deleted-file status ("Deleted" / "Deleted - overwritten"): allocation state of the clusters of a deleted entry.
CREATE TABLE IF NOT EXISTS recovery_status (
  item_id          INTEGER PRIMARY KEY REFERENCES items(id),
  status           TEXT NOT NULL,     -- recoverable|partially_overwritten|overwritten|resident|no_content|unknown
  overwritten_pct  REAL,
  ranges           TEXT,              -- JSON [[file offset, length], ...] of bytes now allocated to other files
  units            INTEGER,           -- clusters / blocks of the entry
  allocated_units  INTEGER,           -- of which allocated now
  unit_size        INTEGER,
  method           TEXT,              -- how the clusters were determined (data runs, contiguous assumption ...)
  allocation_source TEXT,             -- $Bitmap | FAT | exFAT allocation bitmap | block bitmaps
  content          TEXT,              -- available | annotated | excluded | none
  checked_at       REAL,
  job_id           INTEGER
);
CREATE INDEX IF NOT EXISTS ix_recovery_status_status ON recovery_status(status);

-- Signature analysis (content type vs extension), richer than items.ext_mismatch (kept for compatibility).
CREATE TABLE IF NOT EXISTS sig_analysis (
  item_id        INTEGER PRIMARY KEY REFERENCES items(id),
  status         TEXT NOT NULL,       -- match|alias|mismatch|newly_identified|unknown_signature|unknown|not_applicable
  name_ext       TEXT,
  true_ext       TEXT,
  true_mime      TEXT,
  true_category  TEXT,
  detail         TEXT,
  analysed_at    REAL
);
CREATE INDEX IF NOT EXISTS ix_sig_analysis_status ON sig_analysis(status);

-- "Refine volume snapshot": processing steps run later on an evidence item or a selection.
CREATE TABLE IF NOT EXISTS refine_runs (
  id           INTEGER PRIMARY KEY,
  evidence_id  INTEGER,
  job_id       INTEGER,
  actor        TEXT,
  steps        TEXT NOT NULL,         -- JSON list of step ids
  options      TEXT,                  -- JSON settings per step
  item_ids     TEXT,                  -- JSON list (selection) or NULL (whole evidence)
  status       TEXT NOT NULL DEFAULT 'queued',   -- queued|running|done|failed|cancelled
  created_at   REAL,
  started_at   REAL,
  finished_at  REAL,
  result       TEXT                   -- JSON per step
);
CREATE INDEX IF NOT EXISTS ix_refine_runs_ev ON refine_runs(evidence_id);
