-- Saved dashboards / pivots (analyser/features/dashboards.py). Idempotent statements only.
CREATE TABLE IF NOT EXISTS dashboards (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT NOT NULL,
  spec       TEXT NOT NULL,              -- JSON {measure, rows, cols, chart, scope, top}
  created_at REAL NOT NULL,
  created_by TEXT,
  updated_at REAL,
  updated_by TEXT
);
