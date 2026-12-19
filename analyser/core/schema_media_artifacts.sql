-- Media artifacts (analyser/features/media_artifacts.py; docs/validation/media-artifacts.md). Everything here is
-- DERIVED at ingest finalise from items already in the case; original items are never modified.

-- Objects recovered from multi-file caches that are not items themselves: Quick Look thumbnails rendered from
-- thumbnails.data, Chromium blockfile bodies stored inside data_N block files, assembled web-video runs.
-- Content in the case store (CAS) under sha256; provenance in data.
CREATE TABLE IF NOT EXISTS media_derived (
  id              INTEGER PRIMARY KEY,
  kind            TEXT NOT NULL,       -- quicklook_thumbnail | cache_body | video_assembly
  source_item_id  INTEGER NOT NULL,    -- the cache item the object was read from (index.sqlite / index / first piece)
  locator         TEXT NOT NULL,       -- where in the source (rowid / entry offset / group key + run)
  name            TEXT,
  sha256          TEXT,                -- CAS key of the content (NULL when only linked)
  size            INTEGER,
  ext             TEXT,
  thumb_sha256    TEXT,                -- CAS key of a JPEG preview (pictures)
  linked_item_id  INTEGER,             -- the body is an item already in the case (Chromium f_ file, fsCachedData)
  url             TEXT,
  ts              REAL,
  data            TEXT,                -- JSON: provenance, headers, EXIF, fingerprint, notes
  created_at      REAL NOT NULL,
  UNIQUE(source_item_id, kind, locator)
);
CREATE INDEX IF NOT EXISTS ix_media_derived_kind ON media_derived(kind);
CREATE INDEX IF NOT EXISTS ix_media_derived_sha ON media_derived(sha256);

-- Case-level result for each thumbnail (thumbnail item from thumbcache / Thumbs.db, or a Quick Look derived row).
CREATE TABLE IF NOT EXISTS media_thumb_status (
  thumb_key       TEXT PRIMARY KEY,    -- 'item:<id>' | 'derived:<id>'
  thumb_item_id   INTEGER,
  derived_id      INTEGER,
  cache_format    TEXT,                -- thumbcache | thumbs.db | quicklook
  source_status   TEXT NOT NULL,       -- source_present | source_deleted | no_match
  method          TEXT,                -- identical_sha256 | perceptual_hash | recorded_path | recorded_name | none
  best_item_id    INTEGER,
  matches         TEXT,                -- JSON [{item_id, how, distance, deleted}]
  note            TEXT,
  computed_at     REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_media_thumb_status ON media_thumb_status(source_status);

CREATE TABLE IF NOT EXISTS media_live_pair (
  id              INTEGER PRIMARY KEY,
  content_id      TEXT,
  still_item_id   INTEGER NOT NULL,
  movie_item_id   INTEGER,
  method          TEXT NOT NULL,       -- content_identifier | photos_sqlite | content_identifier+photos_sqlite
  artifact_id     INTEGER,
  data            TEXT,
  UNIQUE(still_item_id, movie_item_id)
);

CREATE TABLE IF NOT EXISTS media_video_group (
  id              INTEGER PRIMARY KEY,
  group_key       TEXT NOT NULL UNIQUE,
  signature       TEXT NOT NULL,       -- SHA-256 over the pieces (recomputed only when it changes)
  mode            TEXT,
  pieces          TEXT,
  runs            TEXT,
  gaps            TEXT,
  artifact_id     INTEGER,
  updated_at      REAL NOT NULL
);

-- Sources already processed by a finalise step (so repeated ingests only do new work).
CREATE TABLE IF NOT EXISTS media_done (
  item_id         INTEGER NOT NULL,
  step            TEXT NOT NULL,
  sha256          TEXT,
  PRIMARY KEY (item_id, step)
);
