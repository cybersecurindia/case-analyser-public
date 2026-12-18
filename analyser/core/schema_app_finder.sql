-- App Finder (analyser/features/app_finder.py, engine analyser/extract/app_finder): heuristic decoding of SQLite
-- databases of apps no built-in parser knows. Candidates are investigative aids, not evidence, until the examiner
-- accepts one (then ordinary artifacts are written, linked in af_artifacts). Idempotent statements only.

CREATE TABLE IF NOT EXISTS af_candidates (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id          INTEGER NOT NULL,                 -- the database item
  db_table         TEXT NOT NULL,
  kind             TEXT NOT NULL,                    -- chat | call | contact | location | web | transaction | other
  confidence       REAL NOT NULL,                    -- 0..1 rule score (heuristic, see reasons)
  mapping          TEXT NOT NULL,                    -- JSON: current mapping (accepted one once accepted)
  mapping_detected TEXT,                             -- JSON: mapping as proposed by the engine
  reasons          TEXT,                             -- JSON list of human-readable reasons
  notes            TEXT,                             -- JSON list of caveats (assumed direction rule ...)
  sample           TEXT,                             -- JSON: <= 10 decoded rows (at detection time)
  profile          TEXT,                             -- JSON: column profiles of the table
  joins_found      TEXT,                             -- JSON: foreign keys found for the table
  scores           TEXT,                             -- JSON: score per kind
  row_count        INTEGER,
  app_guess        TEXT,                             -- package / bundle id from the path (reason only)
  app_name         TEXT,                             -- examiner's name for the app (accept)
  status           TEXT NOT NULL DEFAULT 'new',      -- new | accepted | rejected
  decided_by       TEXT,
  decided_at       REAL,
  decision_note    TEXT,
  definition_id    TEXT,                             -- custom artifact definition saved from it (case:<id>)
  artifacts        INTEGER NOT NULL DEFAULT 0,
  engine_version   TEXT,
  item_sha256      TEXT,
  created_at       REAL,
  updated_at       REAL,
  UNIQUE (item_id, db_table)
);
CREATE INDEX IF NOT EXISTS ix_af_cand_status ON af_candidates(status);
CREATE INDEX IF NOT EXISTS ix_af_cand_item ON af_candidates(item_id);

CREATE TABLE IF NOT EXISTS af_scans (
  item_id        INTEGER PRIMARY KEY,
  sha256         TEXT,
  engine_version TEXT,
  scanned_at     REAL,
  tables         INTEGER,
  profiled       INTEGER,
  candidates     INTEGER,
  seconds        REAL,
  wal_applied    INTEGER NOT NULL DEFAULT 0,
  skipped        TEXT,                             -- JSON [{table, reason}]
  error          TEXT
);

CREATE TABLE IF NOT EXISTS af_artifacts (
  artifact_id  INTEGER PRIMARY KEY,
  candidate_id INTEGER NOT NULL,
  item_id      INTEGER
);
CREATE INDEX IF NOT EXISTS ix_af_art_cand ON af_artifacts(candidate_id);

CREATE TABLE IF NOT EXISTS af_entities (
  candidate_id INTEGER NOT NULL,
  entity_id    INTEGER NOT NULL,
  item_id      INTEGER NOT NULL,
  count        INTEGER NOT NULL,
  PRIMARY KEY (candidate_id, entity_id, item_id)
) WITHOUT ROWID;
