-- Custom artifacts (analyser/features/custom_artifacts.py): examiner-defined parsers.
-- def_key = '<scope>:<id>' (scope 'case' = stored here, 'library' = <data_dir>/custom_artifacts/<id>.json).
CREATE TABLE IF NOT EXISTS custom_artifact_defs (     -- case-scoped definitions (JSON body = the definition)
  id          TEXT PRIMARY KEY,
  name        TEXT,
  kind        TEXT,
  version     INTEGER,
  sha256      TEXT,
  enabled     INTEGER NOT NULL DEFAULT 0,             -- applied automatically at ingest
  body        TEXT NOT NULL,
  created_at  REAL,
  modified_at REAL
);
CREATE TABLE IF NOT EXISTS custom_artifact_out (      -- provenance link: artifact -> definition that produced it
  artifact_id INTEGER PRIMARY KEY,
  def_key     TEXT NOT NULL,
  def_id      TEXT,
  def_version INTEGER,
  def_sha256  TEXT,
  item_id     INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_cao_def ON custom_artifact_out(def_key);
CREATE TABLE IF NOT EXISTS custom_artifact_scans (    -- items a definition has looked at (ingest: only new items)
  def_key    TEXT NOT NULL,
  item_id    INTEGER NOT NULL,
  def_sha256 TEXT,
  scanned_at REAL,
  records    INTEGER,
  errors     INTEGER,
  PRIMARY KEY (def_key, item_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS custom_artifact_entities ( -- entity hits added by a definition (removed on re-run)
  def_key   TEXT NOT NULL,
  entity_id INTEGER NOT NULL,
  item_id   INTEGER NOT NULL,
  count     INTEGER NOT NULL,
  PRIMARY KEY (def_key, entity_id, item_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS custom_artifact_runs (
  id            INTEGER PRIMARY KEY,
  def_key       TEXT NOT NULL,
  def_id        TEXT,
  version       INTEGER,
  sha256        TEXT,
  trigger       TEXT,                                 -- manual | ingest
  actor         TEXT,
  job_id        INTEGER,
  started_at    REAL,
  finished_at   REAL,
  items_scanned INTEGER,
  items_matched INTEGER,
  artifacts     INTEGER,
  record_errors INTEGER,
  removed       INTEGER,
  result        TEXT
);
