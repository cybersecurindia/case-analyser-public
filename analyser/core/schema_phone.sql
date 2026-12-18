-- Phone extractions (Cellebrite UFDR reports; analyser/features/phone.py). DERIVED at ingest finalise from the
-- report.xml item and the items expanded from the package; original items and artifacts are never changed.
CREATE TABLE IF NOT EXISTS phone_devices (
  report_item_id     INTEGER PRIMARY KEY REFERENCES items(id),   -- the report.xml item
  evidence_id        INTEGER,
  container_item_id  INTEGER,                 -- the .ufdr item (NULL for an extracted report folder)
  device_artifact_id INTEGER,                 -- phone.device artifact (device profile + acquisition details)
  label              TEXT,
  files_total        INTEGER DEFAULT 0,       -- taggedFiles entries in the report
  files_found        INTEGER DEFAULT 0,       -- matched to an item of the case
  hash_match         INTEGER DEFAULT 0,
  hash_mismatch      INTEGER DEFAULT 0,
  hash_not_stored    INTEGER DEFAULT 0,
  attachments_linked INTEGER DEFAULT 0,
  attachments_unlinked INTEGER DEFAULT 0,
  created_at         REAL
);
CREATE TABLE IF NOT EXISTS phone_files (
  id             INTEGER PRIMARY KEY,
  report_item_id INTEGER NOT NULL REFERENCES items(id),
  file_id        TEXT,                        -- taggedFiles/file/@id
  item_id        INTEGER REFERENCES items(id),
  device_path    TEXT,
  local_path     TEXT,
  fs             TEXT,
  size           INTEGER,
  deleted        TEXT,                        -- as recorded by the extraction tool (Intact / Deleted)
  ctime          REAL, mtime REAL, atime REAL,
  md5            TEXT,                        -- recorded in report.xml
  sha256         TEXT,
  hash_check     TEXT,                        -- match | mismatch | not_stored | missing
  basis          TEXT                         -- how the item was found (device_path | local_path | sha256 | md5)
);
CREATE INDEX IF NOT EXISTS ix_phone_files_report ON phone_files(report_item_id, file_id);
CREATE INDEX IF NOT EXISTS ix_phone_files_item ON phone_files(item_id);
CREATE TABLE IF NOT EXISTS phone_links (
  artifact_id INTEGER NOT NULL REFERENCES artifacts(id),   -- message / e-mail with the attachment
  item_id     INTEGER NOT NULL REFERENCES items(id),       -- the extracted file
  name        TEXT,
  basis       TEXT,                                        -- file_id | local_path | name
  PRIMARY KEY (artifact_id, item_id)
);
CREATE INDEX IF NOT EXISTS ix_phone_links_item ON phone_links(item_id);
