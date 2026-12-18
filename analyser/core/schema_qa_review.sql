-- Peer review / quality assurance (analyser/features/qa_review.py). A second examiner reviews findings and the
-- report. Checklist answers and finding verdicts are APPEND-ONLY (latest row wins; history kept); a signed-off
-- review is frozen. Every write is also audited (hash-chained). Idempotent statements only.
CREATE TABLE IF NOT EXISTS qa_reviews (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  title            TEXT NOT NULL,
  report_id        INTEGER,                 -- the report reviewed (reports.id), optional
  report_files     TEXT,                    -- JSON snapshot [{format, file, sha256}] of that report at opening
  scope            TEXT NOT NULL,           -- JSON [finding id] in scope (snapshot at opening)
  checklist        TEXT NOT NULL,           -- JSON [{key, text}] snapshot of the checklist template at opening
  reviewer         TEXT,
  designation      TEXT,
  status           TEXT NOT NULL DEFAULT 'open',   -- open | signed_off
  conclusion       TEXT,                    -- approved | approved_with_comments | not_approved
  signoff_comment  TEXT,
  signed_off_at    REAL,
  statement        TEXT,                    -- canonical JSON statement that was signed off
  statement_sha256 TEXT,
  signature        BLOB,                    -- detached CMS over `statement` (optional, DSC)
  signature_file   TEXT,                    -- exports/<name>.p7s copy for independent verification
  signer           TEXT,                    -- JSON signer certificate facts
  opened_at        REAL NOT NULL,
  opened_by        TEXT
);

CREATE TABLE IF NOT EXISTS qa_checklist_answers (
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  review_id INTEGER NOT NULL REFERENCES qa_reviews(id),
  key       TEXT NOT NULL,
  answer    TEXT NOT NULL,                  -- yes | no | na
  comment   TEXT,
  at        REAL NOT NULL,
  by        TEXT
);
CREATE INDEX IF NOT EXISTS ix_qa_answers ON qa_checklist_answers(review_id, key, id);

CREATE TABLE IF NOT EXISTS qa_finding_verdicts (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  review_id      INTEGER NOT NULL REFERENCES qa_reviews(id),
  finding_id     INTEGER NOT NULL,
  verdict        TEXT NOT NULL,             -- verified | disputed | query | response (examiner's reply; no status change)
  comment        TEXT,
  finding_sha256 TEXT,                      -- hash of the finding's content when the verdict was given
  at             REAL NOT NULL,
  by             TEXT
);
CREATE INDEX IF NOT EXISTS ix_qa_verdicts ON qa_finding_verdicts(review_id, finding_id, id);
CREATE INDEX IF NOT EXISTS ix_qa_verdicts_f ON qa_finding_verdicts(finding_id);

CREATE TRIGGER IF NOT EXISTS qa_answers_no_update BEFORE UPDATE ON qa_checklist_answers
BEGIN SELECT RAISE(ABORT, 'QA checklist answers are append-only'); END;
CREATE TRIGGER IF NOT EXISTS qa_answers_no_delete BEFORE DELETE ON qa_checklist_answers
BEGIN SELECT RAISE(ABORT, 'QA checklist answers are append-only'); END;
CREATE TRIGGER IF NOT EXISTS qa_verdicts_no_update BEFORE UPDATE ON qa_finding_verdicts
BEGIN SELECT RAISE(ABORT, 'QA finding verdicts are append-only'); END;
CREATE TRIGGER IF NOT EXISTS qa_verdicts_no_delete BEFORE DELETE ON qa_finding_verdicts
BEGIN SELECT RAISE(ABORT, 'QA finding verdicts are append-only'); END;
CREATE TRIGGER IF NOT EXISTS qa_reviews_frozen BEFORE UPDATE ON qa_reviews WHEN OLD.status = 'signed_off'
BEGIN SELECT RAISE(ABORT, 'A signed-off QA review cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS qa_reviews_no_delete BEFORE DELETE ON qa_reviews
BEGIN SELECT RAISE(ABORT, 'QA reviews cannot be deleted'); END;
