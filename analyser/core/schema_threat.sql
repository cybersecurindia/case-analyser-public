-- Threat / IOC analysis (analyser/features/threat.py, docs/validation/threat.md): runs and hits of YARA rule sets,
-- Sigma rule sets, IOC lists and the entropy / PE scan. The rule sets and lists themselves live in the workstation
-- library (<data_dir>/threat.db); every hit keeps a snapshot of the source (name, version, SHA-256) so it stays
-- traceable when the library changes. Idempotent statements only. Item data and artifacts are never modified.

CREATE TABLE IF NOT EXISTS threat_runs (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL,              -- yara | sigma | ioc | entropy
  trigger     TEXT,                       -- manual | after_ingest
  actor       TEXT,
  started_at  REAL NOT NULL,
  finished_at REAL,
  status      TEXT NOT NULL DEFAULT 'running',   -- running | done | failed | cancelled
  params      TEXT,                       -- JSON: scope, limits, thresholds
  sources     TEXT,                       -- JSON: [{uid, name, version, sha256, rules}]
  engine      TEXT,                       -- JSON: engine names / versions
  stats       TEXT,                       -- JSON: scanned, skipped (with reasons), hits, partial ...
  job_id      INTEGER
);

CREATE TABLE IF NOT EXISTS threat_hits (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id         INTEGER NOT NULL,
  kind           TEXT NOT NULL,           -- yara | sigma | ioc | entropy
  source_uid     TEXT NOT NULL,           -- rule set / IOC list uid; 'entropy' for the entropy scan
  source_name    TEXT,
  source_version INTEGER,
  source_sha256  TEXT,
  rule           TEXT NOT NULL,           -- YARA rule (ns:rule) | Sigma title | indicator value | 'high entropy' / 'PE'
  rule_ref       TEXT,                    -- Sigma rule id | indicator type | ...
  severity       TEXT,                    -- critical | high | medium | low | informational (Sigma level / YARA meta)
  tags           TEXT,                    -- JSON list (YARA tags, Sigma tags, ATT&CK ids)
  where_found    TEXT,                    -- 'content' | 'event log record' | 'item hash' | 'entity' | 'artifact' | 'text'
  matched        TEXT,                    -- short matched value / summary
  item_id        INTEGER,                 -- first / only item
  artifact_id    INTEGER,
  ts             REAL,                    -- event time (Sigma), item time otherwise
  items          INTEGER NOT NULL DEFAULT 1,
  detail         TEXT,                    -- JSON: strings + offsets, meta, event fields, context, PE facts ...
  at             REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_threat_hits_kind ON threat_hits(kind, source_uid);
CREATE INDEX IF NOT EXISTS ix_threat_hits_item ON threat_hits(item_id);
CREATE INDEX IF NOT EXISTS ix_threat_hits_run ON threat_hits(run_id);

-- every item a hit concerns (IOC hits can concern many items)
CREATE TABLE IF NOT EXISTS threat_hit_items (
  hit_id      INTEGER NOT NULL,
  item_id     INTEGER NOT NULL,
  artifact_id INTEGER
);
CREATE INDEX IF NOT EXISTS ix_threat_hit_items_item ON threat_hit_items(item_id);
CREATE INDEX IF NOT EXISTS ix_threat_hit_items_hit ON threat_hit_items(hit_id);

-- entropy / PE facts per scanned item (latest entropy run)
CREATE TABLE IF NOT EXISTS threat_entropy (
  item_id   INTEGER PRIMARY KEY,
  run_id    INTEGER,
  sha256    TEXT,
  entropy   REAL,
  scanned   INTEGER,                      -- bytes read
  sampled   INTEGER NOT NULL DEFAULT 0,
  flagged   INTEGER NOT NULL DEFAULT 0,
  reason    TEXT,                         -- why flagged / why not (known format)
  pe        TEXT,                         -- JSON PE quick facts
  at        REAL
);
CREATE INDEX IF NOT EXISTS ix_threat_entropy_flag ON threat_entropy(flagged);
