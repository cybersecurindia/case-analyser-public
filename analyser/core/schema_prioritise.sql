-- Prioritised review (analyser/features/prioritise.py): Active-Learning-style ranking of unreviewed documents.
-- Everything here is DERIVED data ("AI-suggested priority, not a determination"). Item data and coding are never
-- modified by these tables; nothing is ever coded automatically. Idempotent statements only.

-- One project per review field + positive choice (e.g. "Relevance = Relevant").
CREATE TABLE IF NOT EXISTS prio_projects (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  name       TEXT NOT NULL,
  field_id   INTEGER NOT NULL REFERENCES review_fields(id),
  field_key  TEXT NOT NULL,
  positive   TEXT NOT NULL,                -- the choice that is a positive training example
  negatives  TEXT NOT NULL DEFAULT '[]',   -- JSON array of choices that are negative examples (others are ignored)
  settings   TEXT NOT NULL DEFAULT '{}',   -- JSON: retrain_every, auto_retrain, uncertainty_every, mode, seed, C
  active     INTEGER NOT NULL DEFAULT 1,
  model_id   INTEGER,                      -- current model (prio_models.id)
  created_at REAL NOT NULL,
  created_by TEXT
);

-- Append-only model history: every training run, with its label counts and a hash of the exact training labels.
CREATE TABLE IF NOT EXISTS prio_models (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id    INTEGER NOT NULL REFERENCES prio_projects(id),
  version       INTEGER NOT NULL,
  trained_at    REAL NOT NULL,
  trained_by    TEXT,
  trigger       TEXT NOT NULL,             -- manual | auto
  positives     INTEGER NOT NULL,
  negatives     INTEGER NOT NULL,
  documents     INTEGER NOT NULL,          -- documents scored
  features      INTEGER NOT NULL,
  labels_sha256 TEXT NOT NULL,             -- sha256 of "item_id:label" lines (sorted) used for training
  corpus_sig    TEXT NOT NULL,             -- fingerprint of the document set the features were built from
  history_id    INTEGER,                   -- last review_coding_history id included
  params        TEXT NOT NULL,             -- JSON: algorithm + hyper-parameters
  metrics       TEXT,                      -- JSON: cross-validated AUC, histogram, timings
  model         BLOB,                      -- zlib(JSON): vocabulary, idf, coefficients (reproducible scoring)
  model_sha256  TEXT,
  UNIQUE (project_id, version)
);

-- Current scores (of the project's current model). Older scores are reproducible from prio_models.model.
CREATE TABLE IF NOT EXISTS prio_scores (
  project_id INTEGER NOT NULL,
  item_id    INTEGER NOT NULL,
  model_id   INTEGER NOT NULL,
  score      REAL NOT NULL,                -- 0..100 (model probability x 100)
  rank       INTEGER,                      -- 1 = highest score among documents not coded at training time
  PRIMARY KEY (project_id, item_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_prio_scores_score ON prio_scores(project_id, score);

-- Elusion tests: a seeded random sample of low-score, uncoded documents for QC coding.
CREATE TABLE IF NOT EXISTS prio_elusion (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id  INTEGER NOT NULL REFERENCES prio_projects(id),
  model_id    INTEGER NOT NULL,
  cutoff      REAL NOT NULL,               -- documents scoring below this were the "discard pile"
  population  INTEGER NOT NULL,            -- size of the discard pile when the sample was drawn
  found       INTEGER NOT NULL,            -- positives already coded when the sample was drawn
  sample_size INTEGER NOT NULL,
  seed        INTEGER NOT NULL,
  batch_id    INTEGER,
  created_at  REAL NOT NULL,
  created_by  TEXT
);
CREATE TABLE IF NOT EXISTS prio_elusion_items (
  test_id  INTEGER NOT NULL REFERENCES prio_elusion(id),
  item_id  INTEGER NOT NULL,
  position INTEGER NOT NULL,
  score    REAL,
  PRIMARY KEY (test_id, item_id)
) WITHOUT ROWID;
