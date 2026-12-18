-- Fact chronology (analyser/features/chronology.py): dated statements built from findings or entered by the
-- examiner. Derived work product: item data is never modified. Idempotent statements only.

CREATE TABLE IF NOT EXISTS chrono_facts (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused (ids appear in the audit log)
  ts           REAL,                     -- UTC epoch of the (start of the) stated date; NULL = undated
  date_local   TEXT,                     -- the date as entered, wall-clock in `zone`: 2024-03-13T09:32:00 | 2024-03-13 | 2024-03
  zone         TEXT,                     -- zone the date was entered in (IANA name or UTC+hh:mm)
  precision    TEXT NOT NULL DEFAULT 'exact',     -- exact | day | month | approx
  description  TEXT NOT NULL,
  significance TEXT NOT NULL DEFAULT 'supporting', -- key | supporting | background
  status       TEXT NOT NULL DEFAULT 'under_review', -- agreed | disputed | under_review
  issues       TEXT NOT NULL DEFAULT '[]',          -- JSON array of issue labels
  notes        TEXT,                     -- examiner notes (not evidence)
  source       TEXT NOT NULL DEFAULT 'manual',      -- manual | finding
  created_at   REAL NOT NULL,
  created_by   TEXT,
  updated_at   REAL,
  updated_by   TEXT
);
CREATE INDEX IF NOT EXISTS ix_chrono_ts ON chrono_facts(ts);

CREATE TABLE IF NOT EXISTS chrono_fact_people (
  fact_id   INTEGER NOT NULL REFERENCES chrono_facts(id) ON DELETE CASCADE,
  person    TEXT NOT NULL,               -- display name as used in the chronology
  entity_id INTEGER REFERENCES entities(id),
  PRIMARY KEY (fact_id, person)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_chrono_people ON chrono_fact_people(person);

CREATE TABLE IF NOT EXISTS chrono_fact_links (
  fact_id INTEGER NOT NULL REFERENCES chrono_facts(id) ON DELETE CASCADE,
  kind    TEXT NOT NULL,                 -- finding | item
  ref_id  INTEGER NOT NULL,
  PRIMARY KEY (fact_id, kind, ref_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_chrono_links ON chrono_fact_links(kind, ref_id);
