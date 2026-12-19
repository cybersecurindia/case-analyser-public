-- Saved searches: optional description and last-change time (one row per saved_searches row that has either).
-- Kept in a side table so existing case databases need no ALTER TABLE.
CREATE TABLE IF NOT EXISTS saved_search_meta (
  id          INTEGER PRIMARY KEY,          -- saved_searches.id
  description TEXT,
  updated_at  REAL
);
