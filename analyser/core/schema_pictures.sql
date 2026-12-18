-- Picture intelligence (analyser/features/pictures.py). Everything here is DERIVED from the picture's pixels:
-- perceptual fingerprints, a rule-based picture kind and optional AI suggestions. Original items are untouched.
CREATE TABLE IF NOT EXISTS picture_fp (
  item_id     INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
  algo        INTEGER NOT NULL,           -- fingerprint definition version (picture_intel.ALGO)
  source      TEXT NOT NULL,              -- 'native' (original picture) | 'thumbnail' (native not stored in the case)
  phash       TEXT NOT NULL,              -- 64-bit DCT perceptual hash, 16 hex
  dhash       TEXT NOT NULL,              -- 64-bit gradient hash, 16 hex
  phash_c1    TEXT,                       -- pHash of the central 90 %
  phash_c2    TEXT,                       -- pHash of the central 80 %
  hist        BLOB,                       -- 64-bin RGB histogram signature
  width       INTEGER,
  height      INTEGER,
  feats       TEXT,                       -- JSON measurements used by the kind rules
  kind        TEXT,                       -- photo | screenshot | document | graphic | meme | other  (derived)
  confidence  REAL,                       -- rule score 0..1 (not a calibrated probability)
  method      TEXT,                       -- e.g. 'heuristic-v1'
  reasons     TEXT,                       -- JSON list of the rules that fired
  has_qr      INTEGER NOT NULL DEFAULT 0, -- QR finder patterns seen (derived)
  group_id    INTEGER,                    -- look-alike group = smallest item_id in the group; NULL = no look-alike
  ai_tags     TEXT,                       -- JSON [{tag,label,score}] from the optional ONNX classifier; NULL = not run
  faces       INTEGER,                    -- faces found by the optional ONNX detector; NULL = not run
  face_boxes  TEXT,                       -- JSON [{x,y,w,h,score}] as fractions of the picture
  ai_model    TEXT,                       -- models used for ai_tags / faces
  camera      TEXT,                       -- EXIF make/model copied from items.meta (filter)
  has_gps     INTEGER NOT NULL DEFAULT 0, -- EXIF GPS present (filter)
  indexed_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_picfp_kind  ON picture_fp(kind);
CREATE INDEX IF NOT EXISTS ix_picfp_group ON picture_fp(group_id);
CREATE INDEX IF NOT EXISTS ix_picfp_phash ON picture_fp(phash);
