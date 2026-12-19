-- Encryption & Credentials feature (analyser/features/crypto_credentials.py).
-- Records the examiner's explicit, audited decision to use a recovery key / startup key found in the evidence
-- as an unlock key for other BitLocker volumes in the case. The key value itself is stored masked unless the
-- include_secrets processing option was set; a SHA-256 is always kept so the same key is not added twice.
CREATE TABLE IF NOT EXISTS crypto_unlock_keys (
  id          INTEGER PRIMARY KEY,
  evidence_id INTEGER,                 -- evidence the key was FOUND in (may differ from where it is used)
  artifact_id INTEGER,                 -- the crypto.recovery_key artifact it came from
  key_id      TEXT,                    -- BitLocker Identifier / protector GUID
  kind        TEXT NOT NULL,           -- 'recovery_password' | 'bek'
  key_sha256  TEXT NOT NULL,
  key_value   TEXT,                    -- the key, only when include_secrets was set; else NULL
  added_by    TEXT,
  added_at    REAL NOT NULL,
  note        TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_crypto_unlock_sha ON crypto_unlock_keys(key_sha256);
