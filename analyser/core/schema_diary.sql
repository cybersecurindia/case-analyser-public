-- Case diary / contemporaneous examination notes (analyser/features/diary.py).
-- APPEND-ONLY: triggers refuse UPDATE and DELETE; a correction is a new entry that references the corrected one.
-- Each entry is hash-chained to the previous one (entry_hash) and audited ('diary.entry', itself hash-chained).
-- Attachments are references to case items / findings only (snapshot of virtual path + SHA-256 at entry time).
CREATE TABLE IF NOT EXISTS diary_entries (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused
  recorded_at   REAL NOT NULL,          -- server clock (UTC epoch) when the entry was made; not editable
  author        TEXT,                   -- examiner name (X-Examiner)
  kind          TEXT NOT NULL,          -- note | step | observation | decision | communication | handling | correction
  activity_at   REAL,                   -- optional: when the recorded activity took place (if not 'now')
  text          TEXT NOT NULL,
  refs          TEXT NOT NULL DEFAULT '{}',   -- JSON {items: [{id, vpath, sha256}], findings: [{id, title}], evidence: [{id, label}]}
  corrects      INTEGER REFERENCES diary_entries(id),  -- entry this one corrects (kind = correction)
  tool_version  TEXT,
  prev_hash     TEXT NOT NULL,
  entry_hash    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_diary_corrects ON diary_entries(corrects);

CREATE TRIGGER IF NOT EXISTS diary_no_update BEFORE UPDATE ON diary_entries
BEGIN SELECT RAISE(ABORT, 'The case diary is append-only: add a correction entry instead'); END;
CREATE TRIGGER IF NOT EXISTS diary_no_delete BEFORE DELETE ON diary_entries
BEGIN SELECT RAISE(ABORT, 'The case diary is append-only: entries cannot be deleted'); END;
