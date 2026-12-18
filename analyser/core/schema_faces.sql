-- Face clustering (analyser/features/faces.py). OPTIONAL investigative aid: everything here is DERIVED from
-- picture pixels by a face model; a cluster is a set of faces the model finds similar, NOT an identification.
CREATE TABLE IF NOT EXISTS faces (
  id          INTEGER PRIMARY KEY,
  item_id     INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  idx         INTEGER NOT NULL,             -- face number within the picture (left to right, top to bottom)
  x REAL, y REAL, w REAL, h REAL,           -- box as fractions of the orientation-corrected picture
  score       REAL,                         -- detector score
  landmarks   TEXT,                         -- JSON [[x,y] x5] fractions (eyes, nose, mouth corners)
  size_px     INTEGER,                      -- shorter box side in original pixels
  source      TEXT,                         -- native | thumbnail
  embedding   BLOB NOT NULL,                -- 128 x float32 little-endian, unit length
  model       TEXT NOT NULL,                -- embedder tag (embeddings of different models are never compared)
  created_at  REAL NOT NULL,
  UNIQUE(item_id, idx)
);
CREATE INDEX IF NOT EXISTS ix_faces_item ON faces(item_id);

CREATE TABLE IF NOT EXISTS face_scanned (
  item_id     INTEGER PRIMARY KEY REFERENCES items(id) ON DELETE CASCADE,
  faces       INTEGER NOT NULL,
  too_small   INTEGER NOT NULL DEFAULT 0,
  status      TEXT NOT NULL,                -- ok | no_content | error
  detail      TEXT,
  model       TEXT,
  scanned_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS face_clusterings (
  id          INTEGER PRIMARY KEY,
  created_at  REAL NOT NULL,
  created_by  TEXT,
  threshold   REAL NOT NULL,
  k           INTEGER NOT NULL,
  method      TEXT NOT NULL,
  model       TEXT NOT NULL,
  models      TEXT,                         -- JSON detector + embedder names / SHA-256 / licences
  faces       INTEGER NOT NULL,
  clusters    INTEGER NOT NULL,
  singletons  INTEGER NOT NULL,
  seconds     REAL,
  current     INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS face_clusters (
  id            INTEGER PRIMARY KEY,
  clustering_id INTEGER NOT NULL REFERENCES face_clusterings(id) ON DELETE CASCADE,
  ordinal       INTEGER NOT NULL,           -- 1 = largest
  size          INTEGER NOT NULL,
  rep_face_id   INTEGER,
  cohesion      REAL,                       -- mean cosine of members to the cluster centroid
  label         TEXT,                       -- examiner's name for the cluster (examiner work product)
  person_id     INTEGER,                    -- link to a person profile when that feature exists
  note          TEXT,
  label_by      TEXT,
  label_at      REAL,
  carried_from  INTEGER                     -- cluster of the previous clustering whose label was carried over
);
CREATE INDEX IF NOT EXISTS ix_face_clusters_c ON face_clusters(clustering_id, ordinal);

CREATE TABLE IF NOT EXISTS face_members (
  cluster_id  INTEGER NOT NULL REFERENCES face_clusters(id) ON DELETE CASCADE,
  face_id     INTEGER NOT NULL REFERENCES faces(id) ON DELETE CASCADE,
  sim         REAL,                         -- cosine to the cluster centroid
  status      TEXT NOT NULL DEFAULT 'auto', -- auto | confirmed | rejected (examiner review)
  status_by   TEXT,
  status_at   REAL,
  PRIMARY KEY (cluster_id, face_id)
);
CREATE INDEX IF NOT EXISTS ix_face_members_face ON face_members(face_id);
