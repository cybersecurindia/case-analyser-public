-- Portable cases (analyser/features/portable.py).
-- Items kept only so the evidence tree / provenance stays intact in a portable case: the row is present,
-- the native file and extracted text are NOT (stored=0). Empty in ordinary cases.
CREATE TABLE IF NOT EXISTS portable_structural (
  item_id INTEGER PRIMARY KEY REFERENCES items(id)
);
