-- Offline machine translation (analyser/features/translations.py, engine analyser/extract/translate.py).
-- DERIVED data: "Machine translation - not a certified translation". Original item / artifact data is never
-- changed. One row per translation run of one item text or one artifact (chat message); older rows of the same
-- target are kept and marked superseded (history), the current one has superseded = 0.
CREATE TABLE IF NOT EXISTS translations (
  id            INTEGER PRIMARY KEY,
  item_id       INTEGER NOT NULL,          -- item translated (for a chat message: the item the message came from)
  artifact_id   INTEGER,                   -- chat message / artifact translated (NULL = the item's extracted text)
  field         TEXT NOT NULL,             -- 'content' (item text) | 'message' (artifact text)
  source_langs  TEXT,                      -- JSON list of detected source languages (per-sentence detection)
  source_lang   TEXT,                      -- main source language (most characters)
  target_lang   TEXT NOT NULL,             -- 'en' (or 'hi')
  source_sha256 TEXT NOT NULL,             -- SHA-256 of the exact source text translated (stale detection)
  source_chars  INTEGER NOT NULL,
  truncated     INTEGER NOT NULL DEFAULT 0,  -- 1 = only the first MAX_SOURCE_CHARS were translated
  text          TEXT NOT NULL,             -- full translation text
  segments      TEXT NOT NULL,             -- JSON [{s,e,lang,t,ts,te,model,status,via?}] source <-> translation
  models        TEXT NOT NULL,             -- JSON [{id,name,version,sha256,licence,from,to}]
  engine        TEXT,                      -- e.g. 'ctranslate2 4.6.0 / sentencepiece 0.2.0'
  status        TEXT NOT NULL,             -- ok | partial (some sentences had no model) | none
  seconds       REAL,
  job_id        INTEGER,
  created_at    REAL NOT NULL,
  created_by    TEXT,
  superseded    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_translations_item ON translations(item_id, superseded);
CREATE INDEX IF NOT EXISTS ix_translations_art ON translations(artifact_id, superseded);
-- English text of the current translations (rowid = translations.id) - "matched in translation"
CREATE VIRTUAL TABLE IF NOT EXISTS fts_translations USING fts5(text, tokenize = "unicode61 remove_diacritics 2");
