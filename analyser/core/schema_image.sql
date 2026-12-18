-- Disk images as evidence (docs/IMAGES.md). Owner: image-ingest (analyser/ingest/image_ingest.py,
-- analyser/features/images.py). Idempotent statements only.

-- One row per evidence of kind 'image' (acquisition metadata, verification, profile, volumes).
CREATE TABLE IF NOT EXISTS evidence_image (
  evidence_id    INTEGER PRIMARY KEY REFERENCES evidence(id),
  image_path     TEXT NOT NULL,           -- first segment / image file as given
  segments       TEXT,                    -- JSON list of segment paths
  format         TEXT,                    -- ewf | raw | vmdk | vhdi | qcow
  media_size     INTEGER,
  acquisition    TEXT,                    -- JSON: stored hashes, case/evidence numbers, examiner, dates, errors ...
  verify_status  TEXT NOT NULL DEFAULT 'not_run',  -- not_run|running|match|mismatch|no_stored_hash|error
  verify_result  TEXT,                    -- JSON: computed + stored hashes per algorithm, job id, times, error
  profile        TEXT,                    -- triage | user_first | full | full_carve
  volumes        TEXT,                    -- JSON list: id, label, offset, size, scheme, fs_type, encrypted, ...
  scan_complete  INTEGER NOT NULL DEFAULT 0,  -- 1 once the file-system walk finished (resume support)
  notes          TEXT                     -- JSON: e.g. carving not yet available, natives policy
);

-- File-system metadata of items that come from a disk image (item ctime/mtime/atime keep $STANDARD_INFORMATION
-- / inode times; fn_* are $FILE_NAME times).
CREATE TABLE IF NOT EXISTS fs_meta (
  item_id        INTEGER PRIMARY KEY REFERENCES items(id),
  volume_id      TEXT,
  fs_type        TEXT,
  allocated      INTEGER,
  deleted        INTEGER NOT NULL DEFAULT 0,
  mft_entry      INTEGER,
  mft_sequence   INTEGER,
  inode          INTEGER,
  parent_ref     INTEGER,
  attributes     TEXT,                    -- int or JSON list of flags
  owner_sid      TEXT,
  resident       INTEGER,
  fn_created     REAL,
  fn_modified    REAL,
  fn_accessed    REAL,
  fn_changed     REAL,
  changed        REAL,                    -- metadata change time (MFT / inode ctime)
  stream         TEXT,                    -- named data stream (ADS) or NULL
  fs_path        TEXT,                    -- path inside the file system ('/Users/x/a.txt')
  locator        TEXT,                    -- JSON locator for analyser.image.open_locator (re-open without extraction)
  note           TEXT                     -- engine note, e.g. "deleted: content recovered assuming contiguous clusters"
);
CREATE INDEX IF NOT EXISTS ix_fs_meta_deleted ON fs_meta(deleted);
