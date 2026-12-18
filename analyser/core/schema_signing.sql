-- Digital signatures (analyser/features/signing.py): one row per signature produced for a file of this case.
-- The signed file is a new file in exports/; the source file is never modified. Idempotent statements only.
CREATE TABLE IF NOT EXISTS sign_records (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  kind           TEXT NOT NULL,            -- pades | cms
  level          TEXT NOT NULL,            -- PAdES-B-B | PAdES-B-T | CAdES-B-B | CAdES-B-T
  purpose        TEXT,                     -- file | case_manifest | qa_signoff
  source_file    TEXT NOT NULL,            -- name under exports/
  source_sha256  TEXT NOT NULL,
  output_file    TEXT NOT NULL,            -- signed PDF or .p7s under exports/
  output_sha256  TEXT NOT NULL,
  signer_subject TEXT,
  signer_issuer  TEXT,
  signer_serial  TEXT,
  cert_sha256    TEXT,
  cert_not_after TEXT,
  source_kind    TEXT,                     -- pkcs11 | pfx
  token          TEXT,                     -- token label / module name (no PIN, ever)
  tsa_url        TEXT,
  reason         TEXT,
  location       TEXT,
  signed_at      REAL NOT NULL,
  signed_by      TEXT                      -- examiner name sent by the UI (X-Examiner)
);
CREATE INDEX IF NOT EXISTS ix_sign_records_src ON sign_records(source_file);
