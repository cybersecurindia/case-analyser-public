-- Tamper-evident audit log (analyser/core/audit_chain.py). Idempotent statements only.
-- One row per sealed audit row: row_hash = sha256(canonical JSON of the audit row + chain fields || prev_hash).
-- No foreign key on purpose: a deleted audit row must leave its chain entry behind as evidence.
CREATE TABLE IF NOT EXISTS audit_chain (
  audit_id     INTEGER PRIMARY KEY,         -- = audit.id
  prev_hash    TEXT NOT NULL,               -- row_hash of the previous sealed row (genesis hash for the first)
  row_hash     TEXT NOT NULL,
  sealed_at    REAL NOT NULL,
  tool_version TEXT                         -- version of the tool that sealed (and normally wrote) the row
);
