-- Per-evidence time zone for device-local timestamps (analyser/core/timezones.py, analyser/features/timezones.py).
-- Applying / changing it recomputes derived UTC times of records whose basis is local (never 'utc', never a
-- zone stated in the record itself); every change is audited with before/after counts.
CREATE TABLE IF NOT EXISTS evidence_tz (
  evidence_id INTEGER PRIMARY KEY REFERENCES evidence(id),
  tz_name     TEXT NOT NULL,            -- IANA name ('Asia/Kolkata') or fixed offset ('UTC+05:30')
  source      TEXT NOT NULL,            -- examiner | registry | detected
  set_by      TEXT,
  set_at      REAL NOT NULL,
  detail      TEXT                      -- JSON: where the zone came from (artifact id, Windows name, mapping)
);
