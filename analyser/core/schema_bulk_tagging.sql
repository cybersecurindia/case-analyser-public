-- Bulk tagging: tag groups (optionally exclusive), and a change record for every tag batch so it can be undone
-- exactly (analyser/features/bulk_tagging.py). Idempotent statements only. Item data is never modified.

CREATE TABLE IF NOT EXISTS tag_groups (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT NOT NULL UNIQUE COLLATE NOCASE,
  exclusive  INTEGER NOT NULL DEFAULT 0,      -- 1: an item can carry at most one tag of the group
  created_at REAL NOT NULL,
  created_by TEXT
);
-- A tag belongs to at most one group; tags without a row here have no group (unchanged behaviour).
CREATE TABLE IF NOT EXISTS tag_group_members (
  tag_id   INTEGER PRIMARY KEY REFERENCES tags(id) ON DELETE CASCADE,
  group_id INTEGER NOT NULL REFERENCES tag_groups(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS ix_tgm_group ON tag_group_members(group_id);

-- One row per tag change request (tag / untag / undo). Never deleted; undone batches are marked.
CREATE TABLE IF NOT EXISTS tag_batches (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  at           REAL NOT NULL,
  actor        TEXT,
  op           TEXT NOT NULL,                 -- add | remove | undo
  tag_id       INTEGER,
  tag_name     TEXT,
  source       TEXT,                          -- JSON: how the item set was chosen (ids / search / list)
  matched      INTEGER NOT NULL DEFAULT 0,    -- items chosen (before family expansion)
  targeted     INTEGER NOT NULL DEFAULT 0,    -- items chosen incl. family
  added        INTEGER NOT NULL DEFAULT 0,
  removed      INTEGER NOT NULL DEFAULT 0,
  excl_removed INTEGER NOT NULL DEFAULT 0,    -- other tags of an exclusive group removed
  noted        INTEGER NOT NULL DEFAULT 0,    -- existing tag rows whose note was replaced
  undo_of      INTEGER,                       -- op = undo: the batch it reverted
  undone_at    REAL,
  undone_by    TEXT,
  undo_batch   INTEGER
);
CREATE INDEX IF NOT EXISTS ix_tagbatch_at ON tag_batches(at);

-- Exactly which item_tags rows a batch changed and their state, so undo restores the prior state precisely.
--   change '+'  row inserted (note / by_user / at = the inserted values)
--   change '-'  row deleted  (note / by_user / at = the deleted row, re-inserted on undo)
--   change '~'  note replaced (note = old note, new_note = new note)
CREATE TABLE IF NOT EXISTS tag_batch_rows (
  batch_id INTEGER NOT NULL,
  tag_id   INTEGER NOT NULL,
  item_id  INTEGER NOT NULL,
  change   TEXT NOT NULL,
  note     TEXT,
  by_user  TEXT,
  at       REAL,
  new_note TEXT,
  PRIMARY KEY (batch_id, tag_id, item_id)
) WITHOUT ROWID;
