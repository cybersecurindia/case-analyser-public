-- RAW (physical / logical) search over disk images (docs/validation/rawsearch.md). Owner: raw-search agent
-- (analyser/image/rawscan*.py, analyser/features/rawsearch.py). Idempotent statements only.

-- One row per raw search: what was searched (terms, encodings, scope), with which engine, and the outcome.
CREATE TABLE IF NOT EXISTS rawsearch_runs (
  id            INTEGER PRIMARY KEY,
  evidence_id   INTEGER NOT NULL REFERENCES evidence(id),
  job_id        INTEGER,
  status        TEXT NOT NULL DEFAULT 'queued',   -- queued|running|done|failed|cancelled
  params        TEXT NOT NULL,                    -- JSON: terms, scope, options (never keys / passwords)
  variants      TEXT,                             -- JSON: compiled search forms (term x encoding -> bytes / pattern)
  stats         TEXT,                             -- JSON: bytes, seconds, MB/s, workers, per-location counts ...
  hit_count     INTEGER NOT NULL DEFAULT 0,
  truncated     INTEGER NOT NULL DEFAULT 0,
  engine        TEXT,                             -- rawscan version
  image_path    TEXT,
  image_size    INTEGER,
  created_at    REAL NOT NULL,
  created_by    TEXT,
  finished_at   REAL,
  message       TEXT
);

-- One row per hit. Offsets: `offset` is in `source` ('media' = the image's media bytes, else a volume id =
-- the volume's (decrypted) content); media_offset / volume_offset are both filled where they exist.
CREATE TABLE IF NOT EXISTS rawsearch_hits (
  id              INTEGER PRIMARY KEY,
  run_id          INTEGER NOT NULL REFERENCES rawsearch_runs(id),
  term_idx        INTEGER NOT NULL,
  term            TEXT NOT NULL,
  encoding        TEXT NOT NULL,                  -- ASCII | ASCII/Latin-1 | UTF-8 | UTF-16LE | UTF-16BE | Hex
  source          TEXT NOT NULL,
  offset          INTEGER NOT NULL,
  length          INTEGER NOT NULL,
  media_offset    INTEGER,
  volume_id       TEXT,
  volume_offset   INTEGER,
  fs_type         TEXT,
  location        TEXT NOT NULL,                  -- file|resident|deleted|slack|unallocated|fs|outside|encrypted|volume
  label           TEXT,                           -- human description of the location
  owner_path      TEXT,                           -- path inside the file system of the owning entry
  owner_stream    TEXT,                           -- NTFS alternate data stream name
  owner_item_id   INTEGER,                        -- matching case item (fs_meta) where the evidence was indexed
  logical_offset  INTEGER,                        -- offset of the hit inside the owning file / stream
  fragmented      INTEGER NOT NULL DEFAULT 0,     -- 1: found across a junction of two non-adjacent data runs
  junction_from   INTEGER,                        -- fragmented: volume offset where the first run ends ...
  junction_to     INTEGER,                        -- ... and where the next run starts
  spans           TEXT,                           -- where the last byte of the hit lies when it differs
  preview_before  TEXT,
  preview_hit     TEXT,
  preview_after   TEXT,
  context_start   INTEGER,                        -- context = [context_start, +context_len) of `source`
  context_len     INTEGER,
  context_sha256  TEXT,                           -- SHA-256 of the context bytes (+-256) at search time
  finding_id      INTEGER                         -- set when bookmarked
);
CREATE INDEX IF NOT EXISTS ix_rawsearch_hits_run ON rawsearch_hits(run_id, location);
CREATE INDEX IF NOT EXISTS ix_rawsearch_hits_item ON rawsearch_hits(owner_item_id);
