-- Super timeline (analyser/features/supertimeline.py, docs/validation/supertimeline.md): one row per timestamped
-- event of the case, materialised at ingest finalise (incremental) and re-buildable at any time. Derived data only.
CREATE TABLE IF NOT EXISTS st_events (
  id           INTEGER PRIMARY KEY,
  ts           REAL NOT NULL,           -- UTC epoch (as stored in the case: items / fs_meta / artifacts)
  etype        TEXT NOT NULL,           -- fs.si | fs.fn | fs.file | doc.time | email.sent | <artifact type>
  sub          TEXT,                    -- MACB letters (fs.*) or the secondary field of an artifact ('first connected')
  item_id      INTEGER,
  artifact_id  INTEGER,
  evidence_id  INTEGER,
  custodian_id INTEGER,
  basis        TEXT,                    -- time basis of the source value (analyser/core/timezones.py) or NULL = UTC
  flags        INTEGER NOT NULL DEFAULT 0   -- 1 = deleted item, 2 = folder
);
CREATE INDEX IF NOT EXISTS ix_st_ts ON st_events(ts, id);
CREATE INDEX IF NOT EXISTS ix_st_type_ts ON st_events(etype, ts);
CREATE INDEX IF NOT EXISTS ix_st_ev_ts ON st_events(evidence_id, ts);
CREATE INDEX IF NOT EXISTS ix_st_item ON st_events(item_id);
CREATE INDEX IF NOT EXISTS ix_st_art ON st_events(artifact_id);

CREATE TABLE IF NOT EXISTS st_state (
  key   TEXT PRIMARY KEY,
  value TEXT
);
