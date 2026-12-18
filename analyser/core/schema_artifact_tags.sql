-- Artifact-level tags (analyser/features/artifact_tags.py): a tag on ONE parsed record - a chat message, a call,
-- a location, a web visit - rather than on the whole source file. Reuses the case's `tags` table (same names and
-- colours as item tags). Idempotent statements only. Item data and artifacts are never modified.

CREATE TABLE IF NOT EXISTS artifact_tags (
  artifact_id INTEGER NOT NULL,                                   -- artifacts.id (kept by the trigger below)
  tag_id      INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
  note        TEXT,
  by_user     TEXT,
  at          REAL NOT NULL,
  PRIMARY KEY (artifact_id, tag_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_arttags_tag ON artifact_tags(tag_id, artifact_id);

-- A tagged artifact that is deleted by re-processing / a repeated ingest attempt: the tag is not silently lost - the
-- row is archived here with a snapshot of what the artifact was, and the next ingest finalise records it in the
-- audit trail (artifact_tag.orphaned). Append-only.
CREATE TABLE IF NOT EXISTS artifact_tags_removed (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  old_artifact_id INTEGER NOT NULL,
  tag_id      INTEGER,
  tag_name    TEXT,
  item_id     INTEGER,
  type        TEXT,
  locator     TEXT,
  title       TEXT,
  ts          REAL,
  note        TEXT,
  by_user     TEXT,
  tagged_at   REAL,
  removed_at  REAL NOT NULL,
  audited     INTEGER NOT NULL DEFAULT 0
);

CREATE TRIGGER IF NOT EXISTS trg_artifact_tags_on_artifact_delete BEFORE DELETE ON artifacts
WHEN EXISTS (SELECT 1 FROM artifact_tags WHERE artifact_id = old.id)
BEGIN
  INSERT INTO artifact_tags_removed(old_artifact_id, tag_id, tag_name, item_id, type, locator, title, ts, note, by_user,
                                    tagged_at, removed_at)
    SELECT old.id, at.tag_id, t.name, old.item_id, old.type, old.locator, old.title, old.ts, at.note, at.by_user, at.at,
           (julianday('now') - 2440587.5) * 86400.0
    FROM artifact_tags at LEFT JOIN tags t ON t.id = at.tag_id WHERE at.artifact_id = old.id;
  DELETE FROM artifact_tags WHERE artifact_id = old.id;
END;

-- One row per artifact-tag change request (tag / untag / undo); never deleted. Undone batches are marked.
CREATE TABLE IF NOT EXISTS artifact_tag_batches (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  at           REAL NOT NULL,
  actor        TEXT,
  op           TEXT NOT NULL,                 -- add | remove | undo
  tag_id       INTEGER,
  tag_name     TEXT,
  source       TEXT,                          -- JSON: how the artifacts were chosen (ids and/or query)
  matched      INTEGER NOT NULL DEFAULT 0,
  added        INTEGER NOT NULL DEFAULT 0,
  removed      INTEGER NOT NULL DEFAULT 0,
  excl_removed INTEGER NOT NULL DEFAULT 0,    -- other tags of an exclusive tag group removed
  undo_of      INTEGER,
  undone_at    REAL,
  undone_by    TEXT
);
-- Exactly which artifact_tags rows a batch changed ('+' inserted, '-' deleted with the deleted values).
CREATE TABLE IF NOT EXISTS artifact_tag_batch_rows (
  batch_id    INTEGER NOT NULL,
  tag_id      INTEGER NOT NULL,
  artifact_id INTEGER NOT NULL,
  change      TEXT NOT NULL,
  note        TEXT,
  by_user     TEXT,
  at          REAL,
  PRIMARY KEY (batch_id, tag_id, artifact_id)
) WITHOUT ROWID;
