-- Quick-triage file-system listing (analyser/ingest/targeted.py; docs/validation/targeted-processing.md).
-- DERIVED table: written by a targeted ingest with listing 'quick' (e.g. "Analyse remote access only") for EVERY
-- file-system entry of an NTFS volume (allocated, deleted, orphaned), so that a disk image of hundreds of GB is
-- triaged in minutes: only entries matching the module's path patterns become case items; every other entry is
-- recorded here with its file-system METADATA only (no content read, not hashed, not searchable, no case item).
-- Used as metadata only (e.g. remote-access transfer correlation by name / size / path / deleted state, marked
-- "file-system listing only (content not examined)"). Removed when the evidence is processed fully (the entries
-- then become case items) and on re-ingest (analyser/ingest/reingest.py DERIVED_REFS).
CREATE TABLE IF NOT EXISTS fs_index (
  id           INTEGER PRIMARY KEY,
  evidence_id  INTEGER NOT NULL,
  volume       TEXT,                 -- volume id as in fs_meta.volume_id
  path         TEXT NOT NULL,        -- path inside the volume as walked ('/Users/x/a.txt'; deleted collisions keep
                                     -- the engine's ' (deleted #<mft>)' suffix, orphans '/[Orphaned files]/...')
  name_lower   TEXT,                 -- lower-case file name (correlation key)
  size         INTEGER,              -- logical size of the default data stream (NULL for folders)
  is_dir       INTEGER NOT NULL DEFAULT 0,
  deleted      INTEGER NOT NULL DEFAULT 0,
  ctime        REAL,                 -- entry changed ($SI) / inode change time
  mtime        REAL,                 -- modified
  atime        REAL,                 -- accessed
  btime        REAL,                 -- created ($STANDARD_INFORMATION)
  fn_btime     REAL,                 -- created ($FILE_NAME)
  mft_ref      INTEGER,              -- MFT entry number
  mft_seq      INTEGER,              -- MFT sequence number
  parent_ref   INTEGER,              -- parent MFT entry number
  item_id      INTEGER               -- the case item created for this entry (pattern match); NULL = listing only
);
-- the name index is built after the bulk load (analyser/ingest/targeted.py: faster than maintaining it per row)
