-- File provenance / "Connections" index (analyser/features/connections_provenance.py,
-- docs/validation/connections.md). Derived data only: rebuilt from artifacts / items at any time; never evidence.
-- Named schema_provenance so it is applied after schema_image.sql (fs_meta indexes below). Idempotent statements only.

-- One row per normalised match key recorded in an artifact (or a Zone.Identifier stream item):
--   path:<lower path without drive letter>   name:<lower file name>   namesize:<lower name>|<bytes>
--   sha1:<hex>  sha256:<hex>  md5:<hex>  url:<url>  mft:<entry>-<sequence>  vser:<XXXX-XXXX>  vlabel:<lower label>
--   usbser:<lower serial>  vguid:<{GUID}>  drive:<letter>
CREATE TABLE IF NOT EXISTS conn_keys (
  key          TEXT NOT NULL,
  artifact_id  INTEGER,                 -- artifacts.id (NULL for item-sourced keys)
  item_id      INTEGER,                 -- items.id of a Zone.Identifier stream (NULL for artifact keys)
  role         TEXT                     -- record field the key came from (target_path, executable_path, url, ...)
);
CREATE INDEX IF NOT EXISTS ix_conn_keys_key ON conn_keys(key);
CREATE INDEX IF NOT EXISTS ix_conn_keys_art ON conn_keys(artifact_id);

-- Build state: version, high-water marks and counts (staleness detection).
CREATE TABLE IF NOT EXISTS conn_state (
  key   TEXT PRIMARY KEY,
  value TEXT
);

-- Lookups from an artifact back to files (case-insensitive name / path, Amcache SHA-1, USN MFT reference).
CREATE INDEX IF NOT EXISTS ix_items_name_nocase ON items(name COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS ix_items_sha1 ON items(sha1);
CREATE INDEX IF NOT EXISTS ix_fs_meta_path_nocase ON fs_meta(fs_path COLLATE NOCASE);
CREATE INDEX IF NOT EXISTS ix_fs_meta_mft ON fs_meta(mft_entry, mft_sequence);
CREATE INDEX IF NOT EXISTS ix_fs_meta_stream ON fs_meta(stream);
