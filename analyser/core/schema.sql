-- Case Analyser — case database schema (SQLite, WAL mode).
-- All timestamps are REAL unix epoch seconds, UTC. NULL = unknown.
-- Single-writer rule: only the ingest process (or an API job holding the
-- case write lock) writes. Readers may run concurrently (WAL).

PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS case_info (
  key   TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS custodians (
  id   INTEGER PRIMARY KEY,
  name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS evidence (
  id              INTEGER PRIMARY KEY,
  label           TEXT NOT NULL,
  source_root     TEXT NOT NULL,          -- original folder path at ingest time
  custodian_id    INTEGER REFERENCES custodians(id),
  added_at        REAL NOT NULL,
  added_by        TEXT,
  status          TEXT NOT NULL DEFAULT 'queued',  -- queued|running|done|failed
  options         TEXT,                   -- JSON ingest options used
  item_count      INTEGER DEFAULT 0,
  total_bytes     INTEGER DEFAULT 0,
  manifest_sha256 TEXT                    -- sha256 over sorted "relpath\tsize\tsha256\n" of real files
);

-- Every file, folder, container member, email, attachment, embedded object.
CREATE TABLE IF NOT EXISTS items (
  id             INTEGER PRIMARY KEY,
  evidence_id    INTEGER NOT NULL REFERENCES evidence(id),
  parent_id      INTEGER REFERENCES items(id),
  family_id      INTEGER,                 -- id of top-level non-container document (email / loose file); see docs/ARCHITECTURE.md
  custodian_id   INTEGER REFERENCES custodians(id),
  vpath          TEXT NOT NULL,           -- "ev1:/dir/a.zip!/inner/b.eml!/att.pdf"
  name           TEXT NOT NULL,
  ext            TEXT,                    -- lowercase, no dot ('' if none)
  is_dir         INTEGER NOT NULL DEFAULT 0,
  is_container   INTEGER NOT NULL DEFAULT 0,  -- archive / mail store / email with attachments / folder
  archive_depth  INTEGER NOT NULL DEFAULT 0,  -- 0 = real file on disk
  size           INTEGER,
  mime           TEXT,
  category       TEXT,                    -- see analyser/core/categories.py
  ext_mismatch   INTEGER NOT NULL DEFAULT 0,  -- extension disagrees with detected type
  ctime          REAL,
  mtime          REAL,
  atime          REAL,
  doc_time       REAL,                    -- best "document date": email sent, EXIF taken, doc created
  md5            TEXT,
  sha1           TEXT,
  sha256         TEXT,                    -- content hash (also CAS key when stored)
  stored         INTEGER NOT NULL DEFAULT 0,  -- 1 if native bytes are in the case store
  thumb_sha256   TEXT,                    -- CAS key of a JPEG thumbnail
  status         TEXT NOT NULL DEFAULT 'ok',  -- ok|encrypted|corrupt|limit|unsupported|error
  status_detail  TEXT,
  is_duplicate   INTEGER NOT NULL DEFAULT 0,  -- 1 if an earlier item has the same sha256 (or email message hash)
  dup_of         INTEGER,                 -- id of first occurrence
  text_len       INTEGER NOT NULL DEFAULT 0,
  simhash        TEXT,                    -- 16 hex chars, near-duplicate fingerprint
  near_dup_group INTEGER,                 -- items sharing a group are near-duplicates
  lang           TEXT,
  meta           TEXT                     -- JSON: title, author, pages, exif, sheet names, ...
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_items_vpath   ON items(vpath);
CREATE INDEX IF NOT EXISTS ix_items_parent         ON items(parent_id);
CREATE INDEX IF NOT EXISTS ix_items_family         ON items(family_id);
CREATE INDEX IF NOT EXISTS ix_items_sha256         ON items(sha256);
CREATE INDEX IF NOT EXISTS ix_items_category       ON items(category);
CREATE INDEX IF NOT EXISTS ix_items_ext            ON items(ext);
CREATE INDEX IF NOT EXISTS ix_items_evidence       ON items(evidence_id);
CREATE INDEX IF NOT EXISTS ix_items_doc_time       ON items(doc_time);
CREATE INDEX IF NOT EXISTS ix_items_mtime          ON items(mtime);
CREATE INDEX IF NOT EXISTS ix_items_neardup        ON items(near_dup_group);

-- Email-specific fields (one row per email item: .eml, .msg, mbox/pst message).
CREATE TABLE IF NOT EXISTS emails (
  item_id      INTEGER PRIMARY KEY REFERENCES items(id),
  message_id   TEXT,
  in_reply_to  TEXT,
  refs         TEXT,                      -- space-separated Message-IDs
  thread_id    INTEGER,                   -- conversation id (assigned at ingest finalise)
  subject      TEXT,
  from_addr    TEXT,                      -- lowercase address
  from_name    TEXT,
  to_addrs     TEXT,                      -- JSON array of lowercase addresses
  cc_addrs     TEXT,                      -- JSON array
  bcc_addrs    TEXT,                      -- JSON array
  sent_at      REAL,
  attachment_count INTEGER DEFAULT 0,
  msg_hash     TEXT                       -- normalised header+body hash for cross-format dedup
);
CREATE INDEX IF NOT EXISTS ix_emails_thread ON emails(thread_id);
CREATE INDEX IF NOT EXISTS ix_emails_msgid  ON emails(message_id);
CREATE INDEX IF NOT EXISTS ix_emails_from   ON emails(from_addr);

-- Full-text index over items. rowid = items.id. Text stored (needed for snippets/highlight).
CREATE VIRTUAL TABLE IF NOT EXISTS fts_items USING fts5(
  name, content, meta,
  tokenize = "unicode61 remove_diacritics 2 tokenchars 'ऀँंःऺऻ़ािीुूृॄॅॆेैॉॊोौ्ॎॏ॒॑॓॔ॕॖॗॢॣঁংঃ়ািীুূৃৄ৅৆েৈ৉৊োৌ্ৗৢৣਁਂਃ਼ਾਿੀੁੂ੃੄੅੆ੇੈ੉੊ੋੌ੍੎੏੐ੑੰੱੵઁંઃ઼ાિીુૂૃૄૅ૆ેૈૉ૊ોૌ્ૢૣଁଂଃ଼ାିୀୁୂୃୄ୅୆େୈ୉୊ୋୌ୍୎୏୐୑୒୓୔୕ୖୗୢୣஂாிீுூ௃௄௅ெேை௉ொோௌ்ௗఀఁంఃఄ఼ాిీుూృౄ౅ెేై౉ొోౌ్౎౏౐౑౒౓౔ౕౖౢౣಁಂಃ಼ಾಿೀುೂೃೄ೅ೆೇೈ೉ೊೋೌ್೎೏೐೑೒೓೔ೕೖೢೣഀഁംഃ഻഼ാിീുൂൃൄ൅െേൈ൉ൊോൌ്ൗൢൣඁංඃ්෋෌෍෎ාැෑිීු෕ූ෗ෘෙේෛොෝෞෟෲෳًٌٍَُِّْٰٕٖٜٟٓٔٗ٘ٙٚٛٝٞ‌‍'"  -- see analyser/core/fts_tokenizer.py (Indic combining marks kept inside words)
);

-- Parsed records from structured files (browser history, chat messages, EXIF GPS, ...).
CREATE TABLE IF NOT EXISTS artifacts (
  id        INTEGER PRIMARY KEY,
  item_id   INTEGER NOT NULL REFERENCES items(id),
  type      TEXT NOT NULL,                -- e.g. 'web.visit', 'chat.message', 'media.gps'
  category  TEXT NOT NULL,                -- category the record belongs to (Web, Chat, ...)
  ts        REAL,
  title     TEXT,                         -- one-line human summary
  data      TEXT NOT NULL,                -- JSON object of parsed fields
  locator   TEXT                          -- where in the source: 'table=urls;rowid=42', 'line=118'
);
CREATE INDEX IF NOT EXISTS ix_art_item ON artifacts(item_id);
CREATE INDEX IF NOT EXISTS ix_art_type ON artifacts(type);
CREATE INDEX IF NOT EXISTS ix_art_ts   ON artifacts(ts);

CREATE VIRTUAL TABLE IF NOT EXISTS fts_artifacts USING fts5(
  title, body,
  tokenize = "unicode61 remove_diacritics 2 tokenchars 'ऀँंःऺऻ़ािीुूृॄॅॆेैॉॊोौ्ॎॏ॒॑॓॔ॕॖॗॢॣঁংঃ়ািীুূৃৄ৅৆েৈ৉৊োৌ্ৗৢৣਁਂਃ਼ਾਿੀੁੂ੃੄੅੆ੇੈ੉੊ੋੌ੍੎੏੐ੑੰੱੵઁંઃ઼ાિીુૂૃૄૅ૆ેૈૉ૊ોૌ્ૢૣଁଂଃ଼ାିୀୁୂୃୄ୅୆େୈ୉୊ୋୌ୍୎୏୐୑୒୓୔୕ୖୗୢୣஂாிீுூ௃௄௅ெேை௉ொோௌ்ௗఀఁంఃఄ఼ాిీుూృౄ౅ెేై౉ొోౌ్౎౏౐౑౒౓౔ౕౖౢౣಁಂಃ಼ಾಿೀುೂೃೄ೅ೆೇೈ೉ೊೋೌ್೎೏೐೑೒೓೔ೕೖೢೣഀഁംഃ഻഼ാിീുൂൃൄ൅െേൈ൉ൊോൌ്ൗൢൣඁංඃ්෋෌෍෎ාැෑිීු෕ූ෗ෘෙේෛොෝෞෟෲෳًٌٍَُِّْٰٕٖٜٟٓٔٗ٘ٙٚٛٝٞ‌‍'"  -- see analyser/core/fts_tokenizer.py (Indic combining marks kept inside words)
);  -- rowid = artifacts.id

-- Communications (email + chat) for graph / who-talked-to-whom.
CREATE TABLE IF NOT EXISTS comms (
  id          INTEGER PRIMARY KEY,
  item_id     INTEGER REFERENCES items(id),
  artifact_id INTEGER REFERENCES artifacts(id),
  channel     TEXT NOT NULL,              -- 'email' | 'chat' | 'sms' | ...
  sender      TEXT NOT NULL,              -- normalised identifier (lowercase email, E.164-ish phone, name)
  recipient   TEXT NOT NULL,
  ts          REAL
);
CREATE INDEX IF NOT EXISTS ix_comms_pair ON comms(sender, recipient);

-- Extracted entities (emails, phones, urls, ips, ibans, cards, crypto, ...).
CREATE TABLE IF NOT EXISTS entities (
  id      INTEGER PRIMARY KEY,
  type    TEXT NOT NULL,
  value   TEXT NOT NULL,                  -- normalised value
  display TEXT,
  UNIQUE(type, value)
);
CREATE TABLE IF NOT EXISTS entity_hits (
  entity_id INTEGER NOT NULL REFERENCES entities(id),
  item_id   INTEGER NOT NULL REFERENCES items(id),
  count     INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY (entity_id, item_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_enthits_item ON entity_hits(item_id);

-- Keyword lists.
CREATE TABLE IF NOT EXISTS keyword_lists (
  id         INTEGER PRIMARY KEY,
  name       TEXT NOT NULL,
  created_at REAL NOT NULL,
  last_run   REAL
);
CREATE TABLE IF NOT EXISTS keywords (
  id             INTEGER PRIMARY KEY,
  list_id        INTEGER NOT NULL REFERENCES keyword_lists(id) ON DELETE CASCADE,
  term           TEXT NOT NULL,
  is_regex       INTEGER NOT NULL DEFAULT 0,
  case_sensitive INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS keyword_hits (
  keyword_id INTEGER NOT NULL REFERENCES keywords(id) ON DELETE CASCADE,
  item_id    INTEGER NOT NULL REFERENCES items(id),
  count      INTEGER NOT NULL,
  snippet    TEXT,
  PRIMARY KEY (keyword_id, item_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_kwhits_item ON keyword_hits(item_id);

-- Tagging / bookmarks.
CREATE TABLE IF NOT EXISTS tags (
  id    INTEGER PRIMARY KEY,
  name  TEXT NOT NULL UNIQUE,
  color TEXT
);
CREATE TABLE IF NOT EXISTS item_tags (
  item_id INTEGER NOT NULL REFERENCES items(id),
  tag_id  INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
  note    TEXT,
  by_user TEXT,
  at      REAL NOT NULL,
  PRIMARY KEY (item_id, tag_id)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS saved_searches (
  id         INTEGER PRIMARY KEY,
  name       TEXT NOT NULL,
  query      TEXT NOT NULL,               -- JSON SearchRequest
  created_at REAL NOT NULL
);

-- Content store index (see analyser/core/cas.py).
CREATE TABLE IF NOT EXISTS blobs (
  sha256   TEXT PRIMARY KEY,
  pack_no  INTEGER NOT NULL,
  offset   INTEGER NOT NULL,
  orig_len INTEGER NOT NULL,
  chunks   TEXT NOT NULL                  -- JSON [[stored_len, codec], ...]; codec 'z' (zstd) | 'r' (raw); each chunk = CHUNK_SIZE orig bytes (last may be shorter)
) WITHOUT ROWID;

-- Background jobs (ingest, keyword rescan, verify, export).
CREATE TABLE IF NOT EXISTS jobs (
  id          INTEGER PRIMARY KEY,
  kind        TEXT NOT NULL,              -- ingest|keywords|verify|export
  status      TEXT NOT NULL DEFAULT 'queued',  -- queued|running|done|failed|cancelled
  phase       TEXT,
  done        INTEGER DEFAULT 0,
  total       INTEGER DEFAULT 0,
  message     TEXT,
  params      TEXT,                       -- JSON
  result      TEXT,                       -- JSON
  started_at  REAL,
  finished_at REAL,
  pid         INTEGER
);

-- Chain of custody.
CREATE TABLE IF NOT EXISTS audit (
  id     INTEGER PRIMARY KEY,
  at     REAL NOT NULL,
  actor  TEXT,
  action TEXT NOT NULL,                   -- case.create|evidence.add|ingest.done|item.view|item.export|search|tag.add|verify|...
  target TEXT,
  detail TEXT                             -- JSON
);

-- =====================================================================================
-- v2 (feature bundle 1): findings, linked data, hash sets, automation, reports.
-- All statements are idempotent; existing cases are upgraded on open (core/case.py ensure_schema).
-- =====================================================================================

-- Findings (examiner bookmarks) organised in folders = report outline.
CREATE TABLE IF NOT EXISTS finding_folders (
  id          INTEGER PRIMARY KEY,
  parent_id   INTEGER REFERENCES finding_folders(id) ON DELETE CASCADE,
  name        TEXT NOT NULL,
  description TEXT,
  position    INTEGER NOT NULL DEFAULT 0,
  created_at  REAL NOT NULL,
  created_by  TEXT
);

CREATE TABLE IF NOT EXISTS findings (
  id           INTEGER PRIMARY KEY,
  folder_id    INTEGER REFERENCES finding_folders(id) ON DELETE SET NULL,
  position     INTEGER NOT NULL DEFAULT 0,
  title        TEXT NOT NULL,
  comment      TEXT,                     -- examiner narrative
  significance TEXT NOT NULL DEFAULT 'supporting',   -- key | supporting | review
  target_kind  TEXT NOT NULL,            -- item | artifact | excerpt | entity
  item_id      INTEGER REFERENCES items(id),
  artifact_id  INTEGER REFERENCES artifacts(id),
  entity_id    INTEGER REFERENCES entities(id),
  excerpt      TEXT,                     -- JSON, see docs/FEATURES_B1.md §Excerpts
  provenance   TEXT NOT NULL,            -- JSON snapshot at bookmark time (vpath, hashes, sizes, times, evidence, custodian, excerpt_sha256 ...)
  created_at   REAL NOT NULL,
  created_by   TEXT,
  updated_at   REAL,
  updated_by   TEXT
);
CREATE INDEX IF NOT EXISTS ix_findings_folder ON findings(folder_id, position);
CREATE INDEX IF NOT EXISTS ix_findings_item   ON findings(item_id);

-- Linked data attached to a finding (auto-computed and/or added by the examiner).
CREATE TABLE IF NOT EXISTS finding_links (
  id          INTEGER PRIMARY KEY,
  finding_id  INTEGER NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
  kind        TEXT NOT NULL,             -- family | thread | conversation | participant | identifier | connected | duplicate | near_duplicate | related
  item_id     INTEGER REFERENCES items(id),
  artifact_id INTEGER REFERENCES artifacts(id),
  entity_id   INTEGER REFERENCES entities(id),
  label       TEXT,                      -- human summary ("IBAN DE28 … also in 42 items")
  source      TEXT NOT NULL DEFAULT 'auto',   -- auto | examiner
  included    INTEGER NOT NULL DEFAULT 1,     -- examiner can exclude an auto link from reports/exports
  created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_flinks_finding ON finding_links(finding_id);
CREATE INDEX IF NOT EXISTS ix_flinks_item    ON finding_links(item_id);

-- Hash-set matches (sets live in the shared library <data_dir>/hashsets.db; a snapshot of
-- set name/category is stored here so the case stays self-contained).
CREATE TABLE IF NOT EXISTS hash_hits (
  item_id       INTEGER NOT NULL REFERENCES items(id),
  set_uid       TEXT NOT NULL,           -- library set uuid
  set_name      TEXT NOT NULL,
  category      TEXT NOT NULL,           -- known_bad | known_good | alert | custom
  matched_on    TEXT NOT NULL,           -- md5 | sha1 | sha256
  label         TEXT,                    -- per-hash label from the set (e.g. VICS category)
  matched_at    REAL NOT NULL,
  PRIMARY KEY (item_id, set_uid)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_hashhits_cat ON hash_hits(category);

-- Automation rules run after processing (and on demand).
CREATE TABLE IF NOT EXISTS automation_rules (
  id         INTEGER PRIMARY KEY,
  name       TEXT NOT NULL,
  enabled    INTEGER NOT NULL DEFAULT 1,
  condition  TEXT NOT NULL,              -- JSON, see docs/FEATURES_B1.md §Automation
  action     TEXT NOT NULL,              -- JSON
  created_at REAL NOT NULL,
  last_run   REAL,
  last_count INTEGER
);
CREATE TABLE IF NOT EXISTS automation_runs (
  id       INTEGER PRIMARY KEY,
  rule_id  INTEGER REFERENCES automation_rules(id) ON DELETE CASCADE,
  at       REAL NOT NULL,
  trigger  TEXT NOT NULL,                -- after_ingest | manual
  matched  INTEGER NOT NULL,
  detail   TEXT
);

-- Generated reports (outputs live in <case>/exports/).
CREATE TABLE IF NOT EXISTS reports (
  id         INTEGER PRIMARY KEY,
  title      TEXT NOT NULL,
  settings   TEXT NOT NULL,              -- JSON: folders, sections, formats, options
  created_at REAL NOT NULL,
  created_by TEXT,
  files      TEXT                        -- JSON [{format, file, sha256, bytes}]
);
