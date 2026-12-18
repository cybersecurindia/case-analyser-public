-- Key evidence (analyser/features/key_evidence.py): the examiner's star on ONE item (file / e-mail / document) or
-- ONE artifact (a chat message, call, location, web visit ...), in the examiner's order of importance (rank).
-- Each star keeps a snapshot of what the target was when it was starred (path, hashes, times, evidence, custodian,
-- artifact fields) so a later re-processing that changes or removes the target is visible. Idempotent statements
-- only. Item data and artifacts are never modified.

CREATE TABLE IF NOT EXISTS key_evidence (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  kind        TEXT NOT NULL CHECK (kind IN ('item', 'artifact')),
  target_id   INTEGER NOT NULL,                -- items.id (kind item) or artifacts.id (kind artifact)
  item_id     INTEGER,                         -- the item itself, or the source item of the artifact
  note        TEXT,
  rank        INTEGER NOT NULL,                -- 1 = most important; contiguous 1..n
  by_user     TEXT,
  at          REAL NOT NULL,
  snapshot    TEXT NOT NULL,                   -- JSON, see key_evidence.snapshot_of()
  -- denormalised from the snapshot for filtering / sorting
  ttype       TEXT,                            -- item category or artifact type
  evidence_id INTEGER,
  custodian   TEXT,
  doc_ts      REAL,                            -- document date of the item / time of the record (epoch UTC)
  updated_at  REAL,
  updated_by  TEXT,
  UNIQUE (kind, target_id)
);
CREATE INDEX IF NOT EXISTS ix_key_evidence_item ON key_evidence(item_id);
CREATE INDEX IF NOT EXISTS ix_key_evidence_rank ON key_evidence(rank);
