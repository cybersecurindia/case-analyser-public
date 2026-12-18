-- Keyboard review shortcuts (analyser/features/tag_stats.py): up to 9 favourite tags per examiner, per case.
-- Slot n (1..9) is toggled with key n in Analyse; changes are audited ('tag.shortcuts').
CREATE TABLE IF NOT EXISTS tag_shortcuts (
  user    TEXT NOT NULL DEFAULT '',        -- examiner name (X-Examiner); '' when none was given
  slot    INTEGER NOT NULL CHECK (slot BETWEEN 1 AND 9),
  tag_id  INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
  set_at  REAL NOT NULL,
  PRIMARY KEY (user, slot)
) WITHOUT ROWID;
