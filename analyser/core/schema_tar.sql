-- Technology-assisted review / continuous active learning (analyser/features/tar.py, tar_model.py).
-- Rankings, models and estimates are DERIVED data: a review aid. Relevance decisions are the examiner's and live in
-- review_coding / review_coding_history (the review module). Item data is never modified. Idempotent statements only.

-- A review project over a frozen scope (snapshot of a saved search / tag / evidence / search at creation time).
CREATE TABLE IF NOT EXISTS tar_projects (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  name         TEXT NOT NULL,
  scope        TEXT NOT NULL,                -- JSON: how the scope was defined ({type, ...} + description)
  scope_count  INTEGER NOT NULL,
  scope_sha256 TEXT NOT NULL,                -- sha256 of the sorted item ids of the snapshot
  field_id     INTEGER NOT NULL REFERENCES review_fields(id),
  field_key    TEXT NOT NULL,
  positive     TEXT NOT NULL,                -- the choice written for "Relevant"
  negative     TEXT NOT NULL,                -- the choice written for "Not relevant"
  negatives    TEXT NOT NULL DEFAULT '[]',   -- JSON: every choice that counts as a negative training example
  seed_query   TEXT,                         -- optional search used to find the first documents
  settings     TEXT NOT NULL DEFAULT '{}',   -- JSON: seed, C, retrain_every, calibration_every, target_recall, ...
  status       TEXT NOT NULL DEFAULT 'active', -- active | stopped
  model_id     INTEGER,
  created_at   REAL NOT NULL,
  created_by   TEXT
);

CREATE TABLE IF NOT EXISTS tar_scope (
  project_id INTEGER NOT NULL REFERENCES tar_projects(id),
  item_id    INTEGER NOT NULL,
  seed_hit   INTEGER NOT NULL DEFAULT 0,     -- 1 = matched the project's seed query at creation
  PRIMARY KEY (project_id, item_id)
) WITHOUT ROWID;

-- Append-only model history. `labels` keeps the exact training labels so any version can be re-run and its
-- ranking hash compared (POST /tar/projects/{p}/verify).
CREATE TABLE IF NOT EXISTS tar_models (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id     INTEGER NOT NULL REFERENCES tar_projects(id),
  version        INTEGER NOT NULL,
  trained_at     REAL NOT NULL,
  trained_by     TEXT,
  trigger        TEXT NOT NULL,              -- manual | auto | verify
  positives      INTEGER NOT NULL,
  negatives      INTEGER NOT NULL,
  documents      INTEGER NOT NULL,           -- scope documents scored
  features       INTEGER NOT NULL,           -- features with a weight (seen in training documents)
  labels_sha256  TEXT NOT NULL,
  corpus_sig     TEXT NOT NULL,
  vectors_sha256 TEXT NOT NULL,              -- vocabulary + idf fingerprint of the feature vectors
  history_id     INTEGER,                    -- last review_coding_history id included
  params         TEXT NOT NULL,              -- JSON: algorithm, versions, hyper-parameters, seed
  metrics        TEXT,                       -- JSON: timings, top features, counts
  labels         BLOB,                       -- zlib(JSON [[item_id, 0|1], ...])
  model          BLOB,                       -- zlib(JSON): feature names + coefficients + intercept
  model_sha256   TEXT NOT NULL,
  ranking_sha256 TEXT NOT NULL,              -- sha256 of the ranked uncoded item ids (reproducibility check)
  UNIQUE (project_id, version)
);

CREATE TABLE IF NOT EXISTS tar_scores (
  project_id INTEGER NOT NULL,
  item_id    INTEGER NOT NULL,
  model_id   INTEGER NOT NULL,
  score      REAL NOT NULL,                  -- 0..100 (model probability x 100) — a ranking aid
  rank       INTEGER,                        -- 1 = highest among documents uncoded at training time
  PRIMARY KEY (project_id, item_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_tar_scores_rank ON tar_scores(project_id, rank);

-- Append-only log of every decision made through the TAR queue (who, when, why the document was shown).
CREATE TABLE IF NOT EXISTS tar_decisions (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id    INTEGER NOT NULL REFERENCES tar_projects(id),
  item_id       INTEGER NOT NULL,
  decision      TEXT NOT NULL,               -- relevant | not_relevant
  choice        TEXT NOT NULL,               -- the coding choice written
  reason        TEXT NOT NULL,               -- top_ranked | calibration_random | seed_search | random_initial |
                                             -- elusion_sample | examiner_selected
  slot          INTEGER NOT NULL,            -- queue position (number of earlier queue decisions)
  model_version INTEGER,
  rank          INTEGER,
  score         REAL,
  elusion_id    INTEGER,
  coder         TEXT,
  at            REAL NOT NULL,
  note          TEXT
);
CREATE INDEX IF NOT EXISTS ix_tar_decisions_proj ON tar_decisions(project_id, id);

-- Elusion tests: seeded random sample of uncoded (low-ranked) scope documents, coded blind to score.
CREATE TABLE IF NOT EXISTS tar_elusion (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id  INTEGER NOT NULL REFERENCES tar_projects(id),
  model_id    INTEGER,
  min_rank    INTEGER,                       -- only documents ranked below this were eligible (NULL = all uncoded)
  population  INTEGER NOT NULL,              -- eligible uncoded documents when the sample was drawn
  excluded    INTEGER NOT NULL DEFAULT 0,    -- uncoded documents above min_rank (not sampled)
  found       INTEGER NOT NULL,              -- relevant documents already coded when the sample was drawn
  reviewed    INTEGER NOT NULL,              -- scope documents already coded when the sample was drawn
  history_id  INTEGER,                       -- last review_coding_history id at draw time
  sample_size INTEGER NOT NULL,
  seed        INTEGER NOT NULL,
  confidence  REAL NOT NULL,
  created_at  REAL NOT NULL,
  created_by  TEXT
);
CREATE TABLE IF NOT EXISTS tar_elusion_items (
  test_id  INTEGER NOT NULL REFERENCES tar_elusion(id),
  item_id  INTEGER NOT NULL,
  position INTEGER NOT NULL,
  PRIMARY KEY (test_id, item_id)
) WITHOUT ROWID;

-- Project events (create, settings, scope refresh, stop / resume decisions with the statistics shown, exports).
CREATE TABLE IF NOT EXISTS tar_events (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id INTEGER NOT NULL REFERENCES tar_projects(id),
  at         REAL NOT NULL,
  actor      TEXT,
  kind       TEXT NOT NULL,
  detail     TEXT
);
CREATE INDEX IF NOT EXISTS ix_tar_events_proj ON tar_events(project_id, id);
