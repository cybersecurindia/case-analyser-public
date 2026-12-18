-- Duplicate-source detection, "new items only" ingest and re-processing (analyser/ingest/reprocess.py).
-- Idempotent statements only.

-- Fast fingerprint of an evidence source, compared before another source is added to the case.
--   folder: order-independent hash over (relative path, size, mtime) of every file (strict) and over
--           (relative path, size) only (loose: same files, timestamps changed by a copy)
--   image : stored acquisition hash when the image records one, else SHA-256 of the first + last MiB of the media
--           and its size
CREATE TABLE IF NOT EXISTS evidence_fingerprint (
  evidence_id   INTEGER PRIMARY KEY REFERENCES evidence(id),
  kind          TEXT NOT NULL,              -- folder | image
  method        TEXT NOT NULL,              -- manifest | acquisition_hash | head_tail
  fingerprint   TEXT NOT NULL,              -- strict fingerprint
  loose         TEXT,                       -- folder: paths + sizes only
  files         INTEGER,
  bytes         INTEGER,
  computed_at   REAL
);
CREATE INDEX IF NOT EXISTS ix_evfp_fp ON evidence_fingerprint(fingerprint);

-- Files skipped by an ingest in "new items only" mode because the same content (SHA-256) is already in the case.
-- They are NOT items: reconciliation = files found = new items + already present.
CREATE TABLE IF NOT EXISTS evidence_already_present (
  evidence_id      INTEGER NOT NULL REFERENCES evidence(id),
  vpath            TEXT NOT NULL,           -- where it would have been (ev{N}:/... incl. container paths)
  name             TEXT,
  size             INTEGER,
  sha256           TEXT NOT NULL,
  archive_depth    INTEGER NOT NULL DEFAULT 0,
  existing_item_id INTEGER,                 -- the item already in the case with this SHA-256
  recorded_at      REAL,
  PRIMARY KEY (evidence_id, vpath)
);
CREATE INDEX IF NOT EXISTS ix_evap_sha ON evidence_already_present(sha256);
