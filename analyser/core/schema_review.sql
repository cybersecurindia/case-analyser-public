-- Review workflow (analyser/features/review.py, production.py): coding, batches, redaction, productions.
-- Idempotent statements only. Item data is never modified by any of these tables.

CREATE TABLE IF NOT EXISTS review_fields (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  key        TEXT NOT NULL UNIQUE,          -- stable machine name, e.g. 'relevance'
  label      TEXT NOT NULL,
  kind       TEXT NOT NULL,                 -- single | multi | flag | text
  choices    TEXT NOT NULL DEFAULT '[]',    -- JSON array of strings (single / multi)
  position   INTEGER NOT NULL DEFAULT 0,
  active     INTEGER NOT NULL DEFAULT 1,    -- fields are retired, never deleted (history refers to them)
  created_at REAL NOT NULL,
  created_by TEXT
);

-- Current coding per item/field (a cache of the latest history row).
CREATE TABLE IF NOT EXISTS review_coding (
  item_id    INTEGER NOT NULL REFERENCES items(id),
  field_id   INTEGER NOT NULL REFERENCES review_fields(id),
  value      TEXT NOT NULL,                 -- JSON: string | string[] | true
  updated_at REAL NOT NULL,
  updated_by TEXT,
  PRIMARY KEY (item_id, field_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_rcoding_field ON review_coding(field_id);

-- Append-only: every coding change (who / when / old -> new). Never updated or deleted.
CREATE TABLE IF NOT EXISTS review_coding_history (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id        INTEGER NOT NULL REFERENCES items(id),
  field_id       INTEGER NOT NULL REFERENCES review_fields(id),
  field_key      TEXT NOT NULL,
  old_value      TEXT,                      -- JSON or NULL (not coded)
  new_value      TEXT,                      -- JSON or NULL (cleared)
  at             REAL NOT NULL,
  actor          TEXT,
  source         TEXT NOT NULL DEFAULT 'direct',   -- direct | family | duplicate
  source_item_id INTEGER,                   -- the item the reviewer actually coded (propagation)
  batch_id       INTEGER
);
CREATE INDEX IF NOT EXISTS ix_rhist_item  ON review_coding_history(item_id, id);
CREATE INDEX IF NOT EXISTS ix_rhist_actor ON review_coding_history(actor, at);

CREATE TABLE IF NOT EXISTS review_batches (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  name           TEXT NOT NULL,
  source         TEXT NOT NULL,             -- JSON: how the batch set was built
  options        TEXT NOT NULL,             -- JSON: size, keep_families, exclude_duplicates, order
  reviewer       TEXT,
  status         TEXT NOT NULL DEFAULT 'not_started',   -- not_started | in_progress | completed
  checked_out_by TEXT,
  checked_out_at REAL,
  created_at     REAL NOT NULL,
  created_by     TEXT,
  completed_at   REAL
);
CREATE TABLE IF NOT EXISTS review_batch_items (
  batch_id    INTEGER NOT NULL REFERENCES review_batches(id) ON DELETE CASCADE,
  item_id     INTEGER NOT NULL REFERENCES items(id),
  position    INTEGER NOT NULL,
  reviewed_at REAL,
  reviewed_by TEXT,
  PRIMARY KEY (batch_id, item_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_rbitems_item ON review_batch_items(item_id);

-- Redaction sets are data: boxes in page fractions (0..1, origin top-left of the page as rendered).
-- Removing a box sets deleted_at (the row stays for the audit trail).
CREATE TABLE IF NOT EXISTS review_redactions (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  item_id    INTEGER NOT NULL REFERENCES items(id),
  page       INTEGER NOT NULL,              -- 1-based page of the item's rendition
  x0 REAL NOT NULL, y0 REAL NOT NULL, x1 REAL NOT NULL, y1 REAL NOT NULL,
  reason     TEXT NOT NULL,                 -- Privileged | Personal data | Other
  note       TEXT,
  origin     TEXT NOT NULL DEFAULT 'manual',   -- manual | search
  term       TEXT,                          -- search term / pattern that proposed the box
  created_at REAL NOT NULL,
  created_by TEXT,
  deleted_at REAL,
  deleted_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_rredact_item ON review_redactions(item_id);

CREATE TABLE IF NOT EXISTS review_productions (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT NOT NULL,
  status     TEXT NOT NULL DEFAULT 'draft', -- draft | locked
  source     TEXT NOT NULL,                 -- JSON
  settings   TEXT NOT NULL,                 -- JSON
  created_at REAL NOT NULL,
  created_by TEXT,
  locked_at  REAL,
  locked_by  TEXT,
  first_no   INTEGER,
  last_no    INTEGER,
  result     TEXT                           -- JSON: counts, folder, manifest sha256, last run
);
-- Snapshot taken when the production is locked: document order, numbers, withheld flag, redaction boxes.
CREATE TABLE IF NOT EXISTS review_production_docs (
  production_id INTEGER NOT NULL REFERENCES review_productions(id) ON DELETE CASCADE,
  item_id       INTEGER NOT NULL REFERENCES items(id),
  position      INTEGER NOT NULL,
  beg_no        INTEGER,
  end_no        INTEGER,
  pages         INTEGER,
  withheld      INTEGER NOT NULL DEFAULT 0,
  native        INTEGER NOT NULL DEFAULT 0,
  redactions    TEXT,                       -- JSON snapshot of applied boxes
  coding        TEXT,                       -- JSON snapshot of coding values
  PRIMARY KEY (production_id, item_id)
) WITHOUT ROWID;
