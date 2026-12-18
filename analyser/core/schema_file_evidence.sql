-- Single-file evidence (a mobile extraction file: UFDR, CLBX, UFD/UFDX, ADB backup, file-system ZIP/TAR) and
-- iTunes / Finder backup folders flagged as mobile backups. Owner: analyser/ingest/file_evidence.py (docs/MOBILE.md).
-- Idempotent statements only.
CREATE TABLE IF NOT EXISTS evidence_source (
  evidence_id    INTEGER PRIMARY KEY REFERENCES evidence(id),
  kind           TEXT NOT NULL,           -- file | mobile_backup_folder
  path           TEXT NOT NULL,           -- the file (or backup folder) as chosen
  container      TEXT,                    -- detected by content: ufdr | clbx | ufd | ufdx | adb_backup | zip | tar ...
  mobile         INTEGER NOT NULL DEFAULT 0,
  probe          TEXT,                    -- JSON: probe() result when added (device, extraction, encryption ...)
  files          TEXT,                    -- JSON list: the acquisition files (primary + files a descriptor names),
                                          --   rel, path, size, mtime, role; md5/sha1/sha256 once processed
  hashed_at      REAL                     -- when the acquisition hashes were recorded (end of processing)
);
