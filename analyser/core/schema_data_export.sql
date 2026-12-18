-- Data export history (analyser/features/data_export): one row per export (an interrupted export that is resumed
-- keeps its row). Exported files are written outside the case; only this row, the job and the audit records
-- ("data_export.*") are stored in the case. Idempotent statements only.
CREATE TABLE IF NOT EXISTS data_exports (
  id                   INTEGER PRIMARY KEY,
  job_id               INTEGER,              -- latest job (a resume starts a new job)
  first_job_id         INTEGER,
  resumes              INTEGER NOT NULL DEFAULT 0,
  title                TEXT,
  mode                 TEXT,                 -- tree | category | deleted | carved
  dest                 TEXT,                 -- destination folder chosen by the user
  export_root          TEXT,                 -- <dest>/<title> folder actually written
  output_kind          TEXT,                 -- folder | zip
  encrypted            INTEGER NOT NULL DEFAULT 0,
  request              TEXT,                 -- JSON request without the password
  request_sha256       TEXT,
  plan_sha256          TEXT,                 -- SHA-256 over the planned entries (determinism check)
  status               TEXT,                 -- running | done | failed | cancelled
  files                INTEGER,
  bytes                INTEGER,
  manifest_only        INTEGER,
  skipped              INTEGER,
  failed               INTEGER,
  mismatches           INTEGER,
  counts               TEXT,                 -- JSON
  manifest_sha256      TEXT,                 -- SHA-256 of manifest.csv
  manifest_json_sha256 TEXT,
  volumes              TEXT,                 -- JSON [{name, bytes, sha256}] for ZIP output
  by_user              TEXT,
  started_at           REAL,
  finished_at          REAL,
  message              TEXT
);
CREATE INDEX IF NOT EXISTS ix_data_exports_job ON data_exports(job_id);
