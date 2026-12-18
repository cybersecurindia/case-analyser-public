-- Google Takeout (analyser/features/takeout.py). DERIVED links between a Takeout metadata sidecar
-- (Photos '*.json' / '*.supplemental-metadata.json', Drive '*-info.json') and the file it describes, matched by
-- name inside the same folder at ingest finalise. Original items and artifacts are never changed.
CREATE TABLE IF NOT EXISTS takeout_links (
  sidecar_item_id INTEGER NOT NULL REFERENCES items(id),
  target_item_id  INTEGER NOT NULL REFERENCES items(id),
  kind            TEXT NOT NULL,          -- 'photos.metadata' | 'drive.metadata'
  basis           TEXT,                   -- how the match was made
  gps_artifact_id INTEGER,                -- media.gps artifact added from the sidecar (target had no EXIF GPS)
  created_at      REAL,
  PRIMARY KEY (sidecar_item_id, kind)
);
CREATE INDEX IF NOT EXISTS ix_takeout_links_target ON takeout_links(target_item_id);
