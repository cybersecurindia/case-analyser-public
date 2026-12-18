-- Offline AI assistant (analyser/features/assistant.py). OPTIONAL investigative aid: every row here is
-- AI-GENERATED, DERIVED text - never evidence, never a tag or a finding. Original item data is untouched.
CREATE TABLE IF NOT EXISTS assistant_runs (
  id                INTEGER PRIMARY KEY,
  kind              TEXT NOT NULL,          -- ask | summary_conversation | summary_items | summary_person
  question          TEXT,                   -- examiner's question / focus (as typed)
  scope             TEXT,                   -- JSON: conversation_key / item_ids / identifier / options
  lang              TEXT,                   -- answer language requested: en | hi
  status            TEXT NOT NULL,          -- queued | running | done | failed | cancelled
  job_id            INTEGER,
  sources           TEXT,                   -- JSON [{label, item_id, artifact_ids, kind, chars, sha256, vpath}]
  sources_note      TEXT,                   -- e.g. "120 of 640 messages included (context limit)"
  prompt            TEXT,                   -- full prompt given to the model (system + user), exactly
  prompt_sha256     TEXT,
  answer_raw        TEXT,                   -- model output, exactly
  answer_sha256     TEXT,
  result            TEXT,                   -- JSON {sentences:[{text, citations, status, problems, support}], ...}
  supported         INTEGER,                -- sentences that passed the check
  flagged           INTEGER,                -- sentences flagged (unsupported / no citation / bad quote ...)
  model_id          TEXT,
  model_name        TEXT,
  model_sha256      TEXT,
  params            TEXT,                   -- JSON: temperature, top_k, seed, n_ctx, threads, max_tokens, engine ...
  engine            TEXT,
  prompt_tokens     INTEGER,
  completion_tokens INTEGER,
  seconds           REAL,
  tokens_per_s      REAL,
  error             TEXT,
  created_at        REAL NOT NULL,
  created_by        TEXT,
  finished_at       REAL
);
CREATE INDEX IF NOT EXISTS ix_assistant_runs_created ON assistant_runs(created_at);

-- Examiner-saved answers. Always labelled 'AI-generated summary'; only sentences that passed the source check
-- are saved (flagged ones are listed separately), with the items they cite.
CREATE TABLE IF NOT EXISTS assistant_notes (
  id          INTEGER PRIMARY KEY,
  run_id      INTEGER NOT NULL REFERENCES assistant_runs(id),
  label       TEXT NOT NULL DEFAULT 'AI-generated summary',
  title       TEXT NOT NULL,
  text        TEXT NOT NULL,
  sentences   TEXT NOT NULL,                -- JSON (verified sentences with citations)
  excluded    TEXT,                         -- JSON (flagged sentences not saved as text)
  cited_items TEXT NOT NULL,                -- JSON [item_id]
  comment     TEXT,                         -- examiner's own remark
  created_at  REAL NOT NULL,
  created_by  TEXT
);
CREATE INDEX IF NOT EXISTS ix_assistant_notes_run ON assistant_notes(run_id);
