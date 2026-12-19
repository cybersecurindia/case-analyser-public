-- Remote access & file transfers (analyser/features/remote_access.py; docs/validation/remote-access.md).
-- DERIVED tables, rebuilt at ingest finalise and on demand from the remote.session / remote.file_transfer /
-- remote.tool artifacts written by the parsers. The artifacts themselves are never changed: raw values and the
-- parser's time basis stay in artifacts.data; the UTC times here are derived and carry their basis in words.
-- Every correlation is an edge with a named rule and a confidence; nothing is merged silently.

CREATE TABLE IF NOT EXISTS ra_runs (
  id          INTEGER PRIMARY KEY,
  at          REAL NOT NULL,
  actor       TEXT,
  trigger     TEXT,                 -- finalise | manual
  version     TEXT,                 -- correlation rule-set version
  params      TEXT,                 -- JSON parameters used (windows, tolerances)
  counts      TEXT                  -- JSON result counts
);

-- One remote-control session (several log records of the same session are grouped; sources lists them all).
CREATE TABLE IF NOT EXISTS ra_sessions (
  id            INTEGER PRIMARY KEY,
  evidence_id   INTEGER,
  app           TEXT NOT NULL,
  platform      TEXT,
  direction     TEXT,               -- incoming | outgoing | unknown
  local_id      TEXT,
  remote_id     TEXT,
  remote_name   TEXT,
  remote_ip     TEXT,
  remote_port   INTEGER,
  user          TEXT,
  session_type  TEXT,
  auth          TEXT,
  start_utc     REAL,               -- derived UTC (NULL when the zone is unknown and nothing could be derived)
  end_utc       REAL,
  duration_s    REAL,
  start_raw     TEXT,               -- value as recorded
  time_basis    TEXT,               -- parser basis: utc | local:<tz> | local:unknown
  utc_basis     TEXT,               -- how start_utc was derived, in words
  tz_name       TEXT,               -- zone used for the conversion (NULL = none)
  keys          TEXT,               -- JSON list of session keys of the grouped records
  sources       TEXT,               -- JSON [{artifact_id, item_id, log_path, locator, line, raw_line, source}]
  merge_rule    TEXT,               -- why records were grouped (NULL = one record)
  primary_artifact_id INTEGER,
  inferred      INTEGER NOT NULL DEFAULT 0,   -- 1 = inferred from indirect records (e.g. RDP from event logs)
  inference_rule TEXT
);
CREATE INDEX IF NOT EXISTS ix_ra_sessions_ev ON ra_sessions(evidence_id);

-- One file sent / received (records of the same transfer in several logs are grouped).
CREATE TABLE IF NOT EXISTS ra_transfers (
  id            INTEGER PRIMARY KEY,
  evidence_id   INTEGER,
  artifact_id   INTEGER,            -- primary remote.file_transfer artifact (NULL for a derived \\tsclient\ trace)
  session_id    INTEGER,            -- ra_sessions.id
  session_rule  TEXT,               -- session_key | time_window | time_window_open
  app           TEXT,
  platform      TEXT,
  direction     TEXT,               -- to_this_device | from_this_device | unknown
  file_name     TEXT,
  src_path      TEXT,
  dst_path      TEXT,
  size          INTEGER,
  ts_utc        REAL,
  ts_raw        TEXT,
  time_basis    TEXT,
  utc_basis     TEXT,
  tz_name       TEXT,
  status        TEXT,               -- completed | failed | cancelled | unknown (as logged)
  method        TEXT,
  inferred      INTEGER NOT NULL DEFAULT 0,
  inference_rule TEXT,
  sources       TEXT,               -- JSON as ra_sessions.sources
  found         TEXT,               -- found | found_deleted | trace_only | not_found
  found_note    TEXT,
  best_confidence TEXT,             -- high | medium | low | NULL
  notes         TEXT,               -- JSON list of notes (rules skipped and why)
  folder        TEXT,               -- folder named by the log when it does not name the files (AnyDesk)
  files_count   INTEGER
);
CREATE INDEX IF NOT EXISTS ix_ra_transfers_ev ON ra_transfers(evidence_id);
CREATE INDEX IF NOT EXISTS ix_ra_transfers_sess ON ra_transfers(session_id);

-- Correlation edges: transfer -> case item / record, each with exactly one rule.
CREATE TABLE IF NOT EXISTS ra_matches (
  id            INTEGER PRIMARY KEY,
  transfer_id   INTEGER NOT NULL,
  item_id       INTEGER,
  artifact_id   INTEGER,
  rule          TEXT NOT NULL,
  confidence    TEXT NOT NULL,      -- high | medium | low
  detail        TEXT,
  ts            REAL,
  deleted       INTEGER NOT NULL DEFAULT 0,
  overwrite     TEXT                -- recovery_status.status of a deleted entry
);
CREATE INDEX IF NOT EXISTS ix_ra_matches_tr ON ra_matches(transfer_id);

-- Fraud indicators: investigative leads, never findings.
CREATE TABLE IF NOT EXISTS ra_leads (
  id            INTEGER PRIMARY KEY,
  evidence_id   INTEGER,
  kind          TEXT NOT NULL,
  session_id    INTEGER,
  artifact_id   INTEGER,
  item_id       INTEGER,
  ts            REAL,
  delta_s       REAL,
  title         TEXT,
  detail        TEXT                -- JSON
);
CREATE INDEX IF NOT EXISTS ix_ra_leads_ev ON ra_leads(evidence_id);
