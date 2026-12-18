-- Fuzzy search (analyser/features/fuzzy.py). DERIVED case vocabulary built from the full-text index
-- (fts5vocab over fts_items) plus Devanagari words harvested from the stored text, with phonetic and
-- transliteration keys. Used only to expand query terms; original item data is never changed.
CREATE TABLE IF NOT EXISTS fuzzy_terms (
  id       INTEGER PRIMARY KEY,
  term     TEXT NOT NULL,           -- term as indexed (lower case, Latin diacritics folded) or a Devanagari word
  df       INTEGER NOT NULL,        -- number of items containing the term
  script   TEXT NOT NULL,           -- 'latin' | 'deva' | 'other'
  pkey     TEXT,                    -- Indian-name phonetic key (Devanagari: key of its Latin transliteration)
  dm1      TEXT,                    -- Double Metaphone primary / alternate code (Latin words)
  dm2      TEXT,
  translit TEXT                     -- Devanagari: rule-based Latin transliteration
);
CREATE INDEX IF NOT EXISTS ix_fuzzy_terms_term ON fuzzy_terms(term);
CREATE INDEX IF NOT EXISTS ix_fuzzy_terms_pkey ON fuzzy_terms(pkey);
CREATE INDEX IF NOT EXISTS ix_fuzzy_terms_dm1 ON fuzzy_terms(dm1);
CREATE INDEX IF NOT EXISTS ix_fuzzy_terms_dm2 ON fuzzy_terms(dm2);
-- build metadata (key -> value) and the packed deletion-neighbourhood index (key 'del_index', BLOB)
CREATE TABLE IF NOT EXISTS fuzzy_meta (
  key   TEXT PRIMARY KEY,
  value
);
