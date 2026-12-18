-- Person profiles / entity resolution (analyser/features/persons.py, docs/validation/persons.md).
-- Examiner work product: which identifiers the EXAMINER has decided belong to one person. Item data is never
-- modified. Every change is a decision (person_decisions) made of primitive, reversible operations, and is audited.
-- Idempotent statements only.

CREATE TABLE IF NOT EXISTS persons (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused (ids appear in the audit log)
  name          TEXT NOT NULL,
  notes         TEXT,                                 -- examiner notes (not evidence)
  status        TEXT NOT NULL DEFAULT 'active',       -- active | merged | deleted
  merged_into   INTEGER,                              -- person id when status = merged
  photo_item_id INTEGER,                              -- picture chosen by the examiner (items.id)
  created_at    REAL NOT NULL,
  created_by    TEXT,
  updated_at    REAL,
  updated_by    TEXT
);
CREATE INDEX IF NOT EXISTS ix_persons_status ON persons(status);

-- One row per normalised identifier ever attached; person_id NULL = currently attached to nobody.
CREATE TABLE IF NOT EXISTS person_identifiers (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  person_id  INTEGER REFERENCES persons(id),
  kind       TEXT NOT NULL,      -- phone | email | whatsapp | telegram | signal | instagram | facebook | twitter |
                                 -- snapchat | social | upi | bank_account | imei | device | custodian | name
  value      TEXT NOT NULL,      -- normalised value (device: evidence id; custodian: custodian name)
  display    TEXT,
  source     TEXT NOT NULL DEFAULT 'examiner',   -- examiner | suggestion
  basis      TEXT,               -- JSON: the evidence shown when the identifier was attached
  added_at   REAL NOT NULL,
  added_by   TEXT,
  UNIQUE(kind, value)
);
CREATE INDEX IF NOT EXISTS ix_pident_person ON person_identifiers(person_id);

-- Decisions: each examiner action with the primitive operations it applied (undo = inverse, newest first).
CREATE TABLE IF NOT EXISTS person_decisions (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  at         REAL NOT NULL,
  actor      TEXT,
  action     TEXT NOT NULL,      -- create | update | attach | detach | merge | split | delete | reject | unreject | undo
  summary    TEXT NOT NULL,
  ops        TEXT NOT NULL,      -- JSON list of primitive operations
  evidence   TEXT,               -- JSON: suggestion evidence the decision was based on (if any)
  undone_at  REAL,
  undone_by  TEXT,
  undo_of    INTEGER             -- for action = undo: the decision that was reversed
);

-- Suggestions / links the examiner rejected (never proposed again until the rejection is undone).
CREATE TABLE IF NOT EXISTS person_rejections (
  sig         TEXT PRIMARY KEY,  -- suggestion signature or 'pair:<a>|<b>' for a single link
  kind        TEXT NOT NULL,     -- suggestion | pair
  detail      TEXT,              -- JSON
  decision_id INTEGER,
  at          REAL NOT NULL,
  actor       TEXT
) WITHOUT ROWID;

-- Derived: items reached by a person's identifiers (entity hits, communications). Rebuilt after every decision;
-- used by the Analyse "person" filter.
CREATE TABLE IF NOT EXISTS person_items (
  person_id INTEGER NOT NULL,
  item_id   INTEGER NOT NULL,
  via       TEXT NOT NULL,       -- identifier | comms | email
  PRIMARY KEY (person_id, item_id, via)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_pitems_item ON person_items(item_id);
