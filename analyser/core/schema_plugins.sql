-- Examiner plugins (analyser/plugins, analyser/features/plugins.py). Packages live on disk (global or case folder);
-- the case records which plugins are enabled for it, every run, and which records / tags each plugin produced.

-- Per-case enablement. Enabling binds to the package SHA-256 the examiner saw (with its permissions): a package
-- that changes afterwards (upgrade / reinstall) is NOT run until it is enabled again.
CREATE TABLE IF NOT EXISTS plugin_case_state (
  plugin_key      TEXT PRIMARY KEY,           -- "global:<id>" | "case:<id>"
  enabled         INTEGER NOT NULL DEFAULT 0,
  package_sha256  TEXT,                       -- SHA-256 of the package the examiner enabled
  version         TEXT,
  permissions     TEXT,                       -- JSON list shown to and accepted by the examiner
  settings        TEXT,                       -- JSON object: case overrides of plugin.json "settings"
  by_user         TEXT,
  at              REAL
);

-- One row per run (ingest, manual job, report, action); never deleted.
CREATE TABLE IF NOT EXISTS plugin_runs (
  id              INTEGER PRIMARY KEY,
  plugin_key      TEXT NOT NULL,
  plugin_id       TEXT NOT NULL,
  version         TEXT,
  package_sha256  TEXT,
  kind            TEXT,
  trigger         TEXT,                       -- ingest | manual | report | action
  actor           TEXT,
  job_id          INTEGER,
  started_at      REAL,
  finished_at     REAL,
  status          TEXT,                       -- ok | partial | error | refused
  items_scanned   INTEGER DEFAULT 0,
  items_matched   INTEGER DEFAULT 0,
  artifacts       INTEGER DEFAULT 0,
  tags            INTEGER DEFAULT 0,
  errors          INTEGER DEFAULT 0,
  timeouts        INTEGER DEFAULT 0,
  crashes         INTEGER DEFAULT 0,
  result          TEXT,                       -- JSON: counts, error sample, limits applied, parameters
  log             TEXT                        -- JSON list: ctx.log() lines (capped)
);
CREATE INDEX IF NOT EXISTS ix_plugin_runs_key ON plugin_runs(plugin_key);

-- Records written by a plugin (provenance + replace-on-rerun).
CREATE TABLE IF NOT EXISTS plugin_out (
  artifact_id     INTEGER PRIMARY KEY,
  plugin_key      TEXT NOT NULL,
  plugin_id       TEXT NOT NULL,
  version         TEXT,
  package_sha256  TEXT,
  item_id         INTEGER,
  run_id          INTEGER
);
CREATE INDEX IF NOT EXISTS ix_plugin_out_key ON plugin_out(plugin_key);

-- Item tags added by a plugin (so they can be listed / cleared; tag rows carry by_user = "plugin:<id>@<version>").
CREATE TABLE IF NOT EXISTS plugin_tags (
  plugin_key      TEXT NOT NULL,
  item_id         INTEGER NOT NULL,
  tag_id          INTEGER NOT NULL,
  run_id          INTEGER,
  PRIMARY KEY (plugin_key, item_id, tag_id)
) WITHOUT ROWID;

-- Items a parser plugin has examined (ingest runs only new items for the same package).
CREATE TABLE IF NOT EXISTS plugin_scans (
  plugin_key      TEXT NOT NULL,
  item_id         INTEGER NOT NULL,
  package_sha256  TEXT,
  scanned_at      REAL,
  records         INTEGER,
  status          TEXT,
  PRIMARY KEY (plugin_key, item_id)
) WITHOUT ROWID;
