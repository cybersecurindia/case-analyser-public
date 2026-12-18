-- Speech-to-text transcripts and video key frames (analyser/features/transcripts.py). Everything here is DERIVED
-- ("Automatic transcript - verify against the audio"); the native audio/video is never modified. The transcript
-- text is also appended to the item's indexed text (fts_items) between marker lines so search, keyword lists and
-- text excerpts (findings) cover spoken words; text_start/text_end are the UTF-16 offsets of that block / line.
CREATE TABLE IF NOT EXISTS transcripts (
  item_id        INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
  item_sha256    TEXT,                    -- SHA-256 of the native that was transcribed
  engine         TEXT NOT NULL,           -- 'faster-whisper'
  engine_version TEXT,
  model          TEXT NOT NULL,           -- 'whisper-small'
  model_revision TEXT,                    -- Hugging Face revision of the converted weights
  model_sha256   TEXT,                    -- SHA-256 of model.bin (pinned and verified before use)
  language       TEXT,                    -- language the transcript was decoded in
  language_probability REAL,
  language_requested TEXT,                -- auto | any | <code>
  duration       REAL,                    -- seconds of audio
  secs           REAL,                    -- processing time
  segments       INTEGER NOT NULL DEFAULT 0,
  avg_confidence REAL,                    -- mean exp(avg log-prob) of the segments, 0..1 (not calibrated)
  text_start     INTEGER,                 -- UTF-16 offsets of the transcript block in fts_items.content
  text_end       INTEGER,
  detail         TEXT,                    -- JSON: decoder, codec, threads, beam size, VAD, scripts, detection
  created_at     REAL NOT NULL,
  created_by     TEXT
);
CREATE TABLE IF NOT EXISTS transcript_segments (
  item_id        INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  seq            INTEGER NOT NULL,
  start          REAL NOT NULL,           -- seconds from the start of the recording
  "end"          REAL NOT NULL,
  text           TEXT NOT NULL,
  avg_logprob    REAL,
  no_speech_prob REAL,
  confidence     REAL,                    -- exp(avg_logprob), 0..1
  script         TEXT,                    -- writing system of the output text (Devanagari, Latin, ...)
  flag           TEXT,                    -- e.g. repetitive output (likely hallucination)
  text_start     INTEGER,                 -- UTF-16 offsets of this segment's line in fts_items.content
  text_end       INTEGER,
  PRIMARY KEY (item_id, seq)
);
CREATE TABLE IF NOT EXISTS video_keyframes (
  item_id        INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  seq            INTEGER NOT NULL,
  t              REAL NOT NULL,           -- presentation time in seconds
  sha256         TEXT NOT NULL,           -- CAS key of the JPEG (derived thumbnail)
  width          INTEGER,
  height         INTEGER,
  score          REAL,                    -- scene-change score 0..1 (NULL = uniform sample)
  method         TEXT,                    -- scene | uniform
  created_at     REAL NOT NULL,
  PRIMARY KEY (item_id, seq)
);
