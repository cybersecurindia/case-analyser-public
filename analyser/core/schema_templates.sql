-- Case templates by crime type (analyser/features/templates.py): which template versions were applied to the case,
-- what each application created, and the investigative checklist. Examiner work product; item data is never
-- modified. Idempotent statements only.

CREATE TABLE IF NOT EXISTS tpl_applications (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused (ids appear in the audit log)
  template_id   TEXT NOT NULL,
  template_name TEXT NOT NULL,
  version       TEXT NOT NULL,
  sha256        TEXT NOT NULL,           -- SHA-256 of the canonical template JSON that was applied
  source        TEXT NOT NULL,           -- bundled | user
  template_json TEXT NOT NULL,           -- the exact template applied (reproducibility)
  options       TEXT,                    -- JSON: what the examiner chose to apply
  changes       TEXT NOT NULL,           -- JSON: created / skipped objects (keyword lists, rules, folders, checklist)
  applied_at    REAL NOT NULL,
  applied_by    TEXT,
  removed_at    REAL,
  removed_by    TEXT,
  removal       TEXT                     -- JSON: what removal deleted / kept
);

CREATE TABLE IF NOT EXISTS tpl_checklist (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  application_id INTEGER NOT NULL REFERENCES tpl_applications(id) ON DELETE CASCADE,
  template_id    TEXT NOT NULL,
  qid            TEXT NOT NULL,
  position       INTEGER NOT NULL DEFAULT 0,
  question       TEXT NOT NULL,
  hint           TEXT,
  status         TEXT NOT NULL DEFAULT 'open',   -- open | answered | not_applicable
  answer         TEXT,                           -- examiner's note (work product, not evidence)
  updated_at     REAL,
  updated_by     TEXT
);
CREATE INDEX IF NOT EXISTS ix_tpl_checklist_app ON tpl_checklist(application_id, position);
