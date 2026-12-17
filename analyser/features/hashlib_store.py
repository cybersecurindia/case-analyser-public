"""Shared hash-set library ``<data_dir>/hashsets.db`` (docs/FEATURES_B1.md §3).

The library is global (shared by all cases). Cases never reference it at review time: matching copies a snapshot
(set name / category / per-hash label) into the case's ``hash_hits`` table, so a case stays self-contained.

Tables::

    sets(uid PK, name, category, description, source_file, source_sha256, imported_at, entry_count,
         format, source_size, source_mtime, imported_by, stats, tool_version)
    entries(set_uid, md5, sha1, sha256, label)       -- lowercase hex, NULL = not provided by the set
    audit(id, at, actor, action, target, detail)       -- library chain of custody (import / delete)

Import formats (auto-detected, streamed - files may be many GB):

* ``plain``       one MD5 / SHA-1 / SHA-256 per line, ``#`` comments; ``<hash>  <name>`` (md5sum/sha256sum
                  output) keeps the name as the per-hash label.
* ``csv``         delimited text with a header naming a hash column (md5 / sha1 / sha-1 / sha256 / sha-256 / hash)
                  and optional name/label/filename and category columns. Delimiter sniffed (, ; TAB |).
* ``hashdeep``    hashdeep / md5deep audit files (``%%%% size,md5,sha256,filename`` header).
* ``nsrl_legacy`` legacy NSRL ``NSRLFile.txt`` ("SHA-1","MD5","CRC32","FileName",...).
* ``nsrl_rdsv3``  NSRL RDSv3 SQLite (table ``FILE`` with sha256 / sha1 / md5 / file_name; names matched
                  case-insensitively). Any other SQLite file with a table holding md5/sha1/sha256 columns is read
                  the same way (``sqlite``).
* ``vics_json`` / ``caid_json``  Project VIC VICS and CAID OData JSON: ``value[].Media[]`` objects with ``MD5``,
                  ``SHA1`` (``SHA256`` if present) and ``Category`` (kept verbatim as label ``Category <n>``).
                  Parsed by an incremental tokenizer (constant memory, tolerant of unknown fields).

Validation: hex of length 32 / 40 / 64 (per column: md5 = 32, sha1 = 40, sha256 = 64), surrounding whitespace /
quotes removed, lowercased; all-zero placeholder values are rejected; rows without any valid hash are counted as
invalid (first examples kept with their line numbers). Entries are de-duplicated on (md5, sha1, sha256). The
source file's SHA-256, size and mtime are recorded; the import fails if the file changes while it is read.
A set becomes visible only when its import has completed (single transaction).
"""
from __future__ import annotations

import codecs
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import threading
import time
import traceback
import uuid
from collections import OrderedDict
from urllib.parse import quote

from analyser.core.case import TOOL_VERSION

CATEGORIES = ("known_bad", "known_good", "alert", "custom")
CATEGORY_LABEL = {"known_bad": "Known bad", "known_good": "Known good", "alert": "Alert", "custom": "Custom"}
CATEGORY_ORDER = {"known_bad": 0, "alert": 1, "custom": 2, "known_good": 3}
ALGO_LEN = {"md5": 32, "sha1": 40, "sha256": 64}
# hashes of zero-length content: present in many reference sets; never matched against zero-byte items
EMPTY_HASHES = {"d41d8cd98f00b204e9800998ecf8427e", "da39a3ee5e6b4b0d3255bfef95601890afd80709",
                "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"}
LABEL_MAX = 512
BATCH = 20000
READ_CHUNK = 1 << 20
SQLITE_MAGIC = b"SQLite format 3\x00"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sets (
  uid           TEXT PRIMARY KEY,
  name          TEXT NOT NULL,
  category      TEXT NOT NULL,          -- known_bad | known_good | alert | custom
  description   TEXT,
  source_file   TEXT,                   -- absolute path at import time
  source_sha256 TEXT,                   -- SHA-256 of the exact bytes imported
  imported_at   REAL NOT NULL,          -- unix epoch UTC
  entry_count   INTEGER NOT NULL DEFAULT 0,
  format        TEXT,                   -- detected import format
  source_size   INTEGER,
  source_mtime  REAL,
  imported_by   TEXT,
  stats         TEXT,                   -- JSON import statistics (rows, invalid, duplicates, per algorithm)
  tool_version  TEXT
);
CREATE TABLE IF NOT EXISTS entries (
  set_uid TEXT NOT NULL,
  md5     TEXT,
  sha1    TEXT,
  sha256  TEXT,
  label   TEXT
);
CREATE INDEX IF NOT EXISTS ix_entries_set    ON entries(set_uid);
CREATE INDEX IF NOT EXISTS ix_entries_md5    ON entries(md5, set_uid) WHERE md5 IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_entries_sha1   ON entries(sha1, set_uid) WHERE sha1 IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_entries_sha256 ON entries(sha256, set_uid) WHERE sha256 IS NOT NULL;
CREATE TABLE IF NOT EXISTS audit (
  id     INTEGER PRIMARY KEY,
  at     REAL NOT NULL,
  actor  TEXT,
  action TEXT NOT NULL,                 -- hashset.import | hashset.delete
  target TEXT,
  detail TEXT
);
"""

_WRITE_LOCK = threading.Lock()          # one library writer at a time in this process (final import phase, delete)
_SCHEMA_OK: set[str] = set()


class ImportCancelled(Exception):
    pass


# --------------------------------------------------------------------------------------------- paths / connections
def library_path() -> str:
    """<data_dir>/hashsets.db (ANALYSER_DATA_DIR overrides data_dir; see analyser.runtime)."""
    from analyser.runtime import data_dir
    return os.path.join(data_dir(), "hashsets.db")


def file_uri(path: str, **params) -> str:
    """SQLite URI for a filesystem path (percent-encoded; Windows drive and UNC paths supported)."""
    p = os.path.abspath(path).replace("\\", "/")
    if not p.startswith("/"):
        p = "/" + p                       # C:/x -> /C:/x  (file:///C:/x)
    uri = "file://" + quote(p, safe="/:")
    if params:
        uri += "?" + "&".join(f"{k}={v}" for k, v in params.items())
    return uri


def connect(readonly: bool = False) -> sqlite3.Connection | None:
    """Library connection (URI-enabled so read-only ATTACH works). readonly=True returns None if no library yet.
    Write connections are in autocommit mode (isolation_level=None): callers use explicit BEGIN/COMMIT."""
    path = library_path()
    if readonly:
        if not os.path.exists(path):
            return None
        _ensure_schema(path)
        con = sqlite3.connect(file_uri(path, mode="ro"), uri=True, timeout=60, check_same_thread=False)
    else:
        _ensure_schema(path)
        con = sqlite3.connect(file_uri(path), uri=True, timeout=60, check_same_thread=False, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=60000")
    con.execute("PRAGMA cache_size=-131072")       # 128 MiB
    return con


def _ensure_schema(path: str):
    key = os.path.normcase(os.path.abspath(path))
    if key in _SCHEMA_OK and os.path.exists(path):
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(file_uri(path), uri=True, timeout=60, isolation_level=None)
    try:
        con.execute("PRAGMA busy_timeout=60000")
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA journal_size_limit=67108864")
        con.executescript(SCHEMA)
        con.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', '1')")
        con.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('created_at', ?)", (str(time.time()),))
    finally:
        con.close()
    _SCHEMA_OK.add(key)


def library_attach_uri() -> str | None:
    """Read-only URI of the library for ``ATTACH DATABASE ? AS lib`` (connection must be opened with uri=True)."""
    path = library_path()
    if not os.path.exists(path):
        return None
    _ensure_schema(path)
    return file_uri(path, mode="ro")


# --------------------------------------------------------------------------------------------- read API
def _iso(t):
    from analyser.api.util import iso
    return iso(t)


def set_out(r) -> dict:
    stats = None
    try:
        stats = json.loads(r["stats"]) if r["stats"] else None
    except ValueError:
        stats = None
    return {"uid": r["uid"], "name": r["name"], "category": r["category"], "description": r["description"],
            "source_file": r["source_file"], "source_sha256": r["source_sha256"], "imported_at": _iso(r["imported_at"]),
            "entry_count": r["entry_count"], "format": r["format"], "source_size": r["source_size"],
            "imported_by": r["imported_by"], "tool_version": r["tool_version"], "stats": stats}


def list_sets() -> list[dict]:
    con = connect(readonly=True)
    if con is None:
        return []
    try:
        rows = con.execute("SELECT * FROM sets").fetchall()
    finally:
        con.close()
    rows.sort(key=lambda r: (CATEGORY_ORDER.get(r["category"], 9), (r["name"] or "").lower(), r["imported_at"]))
    return [set_out(r) for r in rows]


def get_set(uid: str) -> dict | None:
    con = connect(readonly=True)
    if con is None:
        return None
    try:
        r = con.execute("SELECT * FROM sets WHERE uid=?", (uid,)).fetchone()
    finally:
        con.close()
    return set_out(r) if r else None


def library_audit(limit: int = 200) -> list[dict]:
    con = connect(readonly=True)
    if con is None:
        return []
    try:
        rows = con.execute("SELECT id, at, actor, action, target, detail FROM audit ORDER BY id DESC LIMIT ?",
                           (limit,)).fetchall()
    finally:
        con.close()
    out = []
    for r in rows:
        try:
            d = json.loads(r["detail"]) if r["detail"] else None
        except ValueError:
            d = r["detail"]
        out.append({"id": r["id"], "at": _iso(r["at"]), "actor": r["actor"], "action": r["action"],
                    "target": r["target"], "detail": d})
    return out


def delete_set(uid: str, actor: str | None = None) -> dict:
    """Remove a set and its entries (audited in the library). Cases keep their hash_hits snapshot."""
    if not _WRITE_LOCK.acquire(timeout=120):
        raise RuntimeError("The hash-set library is busy (an import is being committed) - retry shortly")
    try:
        con = connect()
        try:
            r = con.execute("SELECT * FROM sets WHERE uid=?", (uid,)).fetchone()
            if r is None:
                raise KeyError(uid)
            con.execute("BEGIN IMMEDIATE")
            try:
                n = con.execute("DELETE FROM entries WHERE set_uid=?", (uid,)).rowcount
                con.execute("DELETE FROM sets WHERE uid=?", (uid,))
                con.execute("INSERT INTO audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
                            (time.time(), actor, "hashset.delete", uid, json.dumps(
                                {"name": r["name"], "category": r["category"], "entries": n,
                                 "source_sha256": r["source_sha256"], "source_file": r["source_file"]})))
                con.execute("COMMIT")
            except BaseException:
                con.execute("ROLLBACK")
                raise
            _checkpoint(con)
            return {"ok": True, "uid": uid, "deleted_entries": n}
        finally:
            con.close()
    finally:
        _WRITE_LOCK.release()


def _checkpoint(con):
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        pass


# --------------------------------------------------------------------------------------------- validation
_HEX_RE = re.compile(r"[0-9a-f]+")


def norm_hash(value, algo: str | None = None) -> str | None:
    """Normalised lowercase hex hash, or None if missing/invalid. algo restricts the length (md5/sha1/sha256)."""
    if value is None:
        return None
    s = str(value).strip().strip('"\'').strip().lower()
    if not s:
        return None
    n = len(s)
    if algo is not None:
        if n != ALGO_LEN[algo]:
            return None
    elif n not in (32, 40, 64):
        return None
    if not _HEX_RE.fullmatch(s) or s.count("0") == n:      # all-zero = placeholder, not a hash
        return None
    return s


def algo_of(h: str) -> str:
    return {32: "md5", 40: "sha1", 64: "sha256"}[len(h)]


class _Stats:
    def __init__(self):
        self.rows = 0               # data rows / records read
        self.staged = 0             # rows with >= 1 valid hash (before de-duplication)
        self.invalid_rows = 0       # rows without any valid hash
        self.invalid_fields = 0     # hash fields present but malformed / placeholder
        self.examples: list[dict] = []

    def bad(self, where, text):
        self.invalid_rows += 1
        if len(self.examples) < 10:
            self.examples.append({"at": where, "text": str(text)[:200]})

    def as_dict(self) -> dict:
        return {"rows": self.rows, "valid_rows": self.staged, "invalid_rows": self.invalid_rows,
                "invalid_fields": self.invalid_fields, "invalid_examples": self.examples}


# --------------------------------------------------------------------------------------------- format detection
_PLAIN_RE = re.compile(r"^([0-9A-Fa-f]{64}|[0-9A-Fa-f]{40}|[0-9A-Fa-f]{32})(?:$|[\s,;|*]+(.*)$)")
_HDR_HASH = {"md5": "md5", "md5hash": "md5", "md5sum": "md5", "hashmd5": "md5", "md5digest": "md5",
             "md5value": "md5",
             "sha1": "sha1", "sha1hash": "sha1", "sha1sum": "sha1", "hashsha1": "sha1", "sha1digest": "sha1",
             "sha1value": "sha1",
             "sha256": "sha256", "sha256hash": "sha256", "sha256sum": "sha256", "hashsha256": "sha256",
             "sha256digest": "sha256", "sha256value": "sha256",
             "hash": "any", "hashvalue": "any", "digest": "any", "filehash": "any", "hashes": "any"}
_HDR_LABEL = ["label", "name", "filename", "file", "title", "description", "comment", "filepath", "path",
              "mediafilename", "relativefilepath"]
_HDR_CAT = ["category", "cat", "classification", "class", "series"]


def _hkey(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(s).strip().strip('"\'').lower())


def map_header(cells: list[str]) -> dict:
    """{'hash': [(idx, algo|'any')], 'label': idx|None, 'category': idx|None}"""
    keys = [_hkey(c) for c in cells]
    hashes, seen = [], set()
    for i, k in enumerate(keys):
        a = _HDR_HASH.get(k)
        if a and (a == "any" or a not in seen):
            hashes.append((i, a))
            seen.add(a)
    label = next((keys.index(k) for k in _HDR_LABEL if k in keys), None)
    cat = next((keys.index(k) for k in _HDR_CAT if k in keys), None)
    return {"hash": hashes, "label": label, "category": cat, "keys": keys}


def _detect_encoding(head: bytes) -> str:
    if head.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if head.startswith(b"\xff\xfe") or head.startswith(b"\xfe\xff"):
        return "utf-16"
    sample = head[:4096]
    if len(sample) >= 4 and sample.count(b"\x00") > len(sample) // 4:
        even = sample[0::2].count(0)
        odd = sample[1::2].count(0)
        return "utf-16-be" if even > odd else "utf-16-le"
    return "utf-8"


def _sniff_delim(line: str) -> str:
    counts = {d: line.count(d) for d in (",", ";", "\t", "|")}
    d = max(counts, key=lambda k: counts[k])
    return d if counts[d] else ","


def detect_format(path: str) -> tuple[str, dict]:
    """(format, info). Raises ValueError for unsupported / unrecognised files."""
    with open(path, "rb") as f:
        head = f.read(65536)
    if not head:
        raise ValueError("The file is empty")
    if head.startswith(SQLITE_MAGIC):
        return _sqlite_info(path)
    if head[:4] == b"PK\x03\x04":
        raise ValueError("This is a ZIP archive - extract the hash set (e.g. the NSRL RDS .db or VICS .json) first")
    if head[:2] == b"\x1f\x8b" or head[:3] == b"BZh" or head[:6] == b"7z\xbc\xaf\x27\x1c":
        raise ValueError("This is a compressed archive - extract the hash set first")
    enc = _detect_encoding(head)
    text = head.decode(enc, errors="replace").lstrip("\ufeff")
    stripped = text.lstrip()
    if stripped[:1] in ("{", "["):
        low = text.lower()
        if "caid" in low:
            fmt = "caid_json"
        elif "odata" in low or '"media"' in low or "vics" in low:
            fmt = "vics_json"
        else:
            fmt = "json"
        return fmt, {"encoding": enc}
    lines = text.splitlines()
    if len(head) == 65536 and len(lines) > 1:
        lines = lines[:-1]                        # last line may be truncated
    for idx, line in enumerate(lines):
        s = line.strip()
        if s.startswith("%%%%"):
            for hl in lines[idx:idx + 20]:
                hs = hl.strip()
                if hs.startswith("%%%%") and "," in hs:
                    cells = [c.strip() for c in hs[4:].split(",")]
                    m = map_header(cells)
                    if m["hash"]:
                        return "hashdeep", {"encoding": enc, "delimiter": ",", "header": cells, "columns": m}
            raise ValueError("hashdeep file without a '%%%% size,md5,...' header line")
        if not s or s.startswith("#"):
            continue
        if _PLAIN_RE.match(s):
            return "plain", {"encoding": enc}
        delim = _sniff_delim(s)
        cells = next(csv.reader([s], delimiter=delim))
        m = map_header(cells)
        if m["hash"]:
            k = set(m["keys"])
            legacy = {"sha1", "md5", "crc32", "filename"} <= k
            return ("nsrl_legacy" if legacy else "csv"), {"encoding": enc, "delimiter": delim, "header": cells,
                                                          "columns": m}
        raise ValueError(f"Unrecognised hash set format: the first line ({s[:80]!r}) is neither a hash nor a header "
                         f"naming an md5 / sha1 / sha256 / hash column")
    raise ValueError("The file contains no hashes")


def _sqlite_info(path: str) -> tuple[str, dict]:
    con = sqlite3.connect(file_uri(path, mode="ro", immutable=1), uri=True)
    try:
        objs = con.execute("SELECT name, type FROM sqlite_master WHERE type IN ('table','view')").fetchall()
        best = None
        for name, typ in sorted(objs, key=lambda o: (o[0].lower() != "file", o[1] != "table", o[0].lower())):
            cols = [r[1] for r in con.execute(f'PRAGMA table_info("{name.replace(chr(34), chr(34) * 2)}")')]
            m = map_header(cols)
            named = [(cols[i], a) for i, a in m["hash"] if a != "any"]
            if named:
                best = {"table": name, "type": typ, "hash_columns": named,
                        "label_column": cols[m["label"]] if m["label"] is not None else None,
                        "category_column": cols[m["category"]] if m["category"] is not None else None}
                break
    except sqlite3.DatabaseError as e:
        raise ValueError(f"Unreadable SQLite file: {e}")
    finally:
        con.close()
    if best is None:
        raise ValueError("SQLite file without a table holding md5 / sha1 / sha256 columns (expected NSRL RDSv3 'FILE')")
    return ("nsrl_rdsv3" if best["table"].lower() == "file" else "sqlite"), best


# --------------------------------------------------------------------------------------------- streaming readers
class _HashingRaw(io.RawIOBase):
    """Raw reader that hashes (SHA-256) and counts every byte read from the source file."""

    def __init__(self, f):
        self.f = f
        self.h = hashlib.sha256()
        self.n = 0

    def readable(self):
        return True

    def readinto(self, b):
        n = self.f.readinto(b)
        if n:
            self.h.update(memoryview(b)[:n])
            self.n += n
        return n

    def drain(self):
        """Hash the rest of the file (bytes the parser did not need)."""
        while True:
            b = self.f.read(READ_CHUNK)
            if not b:
                break
            self.h.update(b)
            self.n += len(b)


def file_sha256(path: str, progress=None, cancelled=None) -> tuple[str, int]:
    h, n = hashlib.sha256(), 0
    with open(path, "rb") as f:
        while True:
            b = f.read(READ_CHUNK)
            if not b:
                break
            h.update(b)
            n += len(b)
            if progress:
                progress(done=n)
            if cancelled and cancelled():
                raise ImportCancelled()
    return h.hexdigest(), n


# JSON tokens: string (with/without closing quote), structural character, bare literal (number/true/false/null)
_JTOK = re.compile(r'\s*(?:"([^"\\]*(?:\\.[^"\\]*)*)(")?|([{}\[\],:])|([^\s{}\[\],:"]+))', re.S)
_JSON_ENTRY_ARRAYS = {"media", "value"}
_JSON_FIELDS = {"md5": "md5", "sha1": "sha1", "sha256": "sha256", "category": "category"}


def _junescape(s: str) -> str:
    if "\\" not in s:
        return s
    try:
        return json.loads('"' + s + '"')
    except ValueError:
        return s


def json_tokens(chunks):
    """Incremental JSON tokenizer over an iterable of text chunks. Yields (kind, value): kind is one of
    '{' '}' '[' ']' ':' ',' 'str' 'lit'. Tolerant: never raises on malformed input."""
    buf, eof = "", False
    it = iter(chunks)
    while True:
        pos, n = 0, len(buf)
        while pos < n:
            m = _JTOK.match(buf, pos)
            if m is None:                         # only whitespace left
                pos = n
                break
            s, close, punct, lit = m.group(1, 2, 3, 4)
            if punct is not None:
                yield punct, None
            elif lit is not None:
                if m.end() == n and not eof:      # literal may continue in the next chunk
                    break
                yield "lit", lit
            else:
                if close is None and not eof:     # string continues in the next chunk
                    break
                yield "str", s
            pos = m.end()
        if eof:
            return
        chunk = next(it, None)
        if chunk is None:
            eof = True
            chunk = ""
        buf = buf[pos:] + chunk


def iter_json_records(tokens):
    """Hash records from VICS / CAID OData JSON: every object that is an element of an array named 'Media' or
    'value' (any depth, case-insensitive) or of a top-level array. Yields dicts with md5/sha1/sha256/category."""
    stack: list[list] = []        # [is_obj, key_in_parent, current_key, record|None]
    for kind, val in tokens:
        if kind == "{" or kind == "[":
            top = stack[-1] if stack else None
            ckey = (top[2] if top[0] else top[1]) if top is not None else None
            if kind == "{":
                rec = None
                if top is not None and not top[0] and (top[1] is None and len(stack) == 1 or
                                                       (top[1] or "").lower() in _JSON_ENTRY_ARRAYS):
                    rec = {}
                stack.append([True, ckey, None, rec])
            else:
                stack.append([False, ckey, None, None])
            continue
        if kind == "}" or kind == "]":
            if not stack:
                continue
            fr = stack.pop()
            if fr[0] and fr[3]:
                yield fr[3]
            if stack and stack[-1][0]:
                stack[-1][2] = None
            continue
        if kind == ":":
            continue
        if kind == ",":
            if stack and stack[-1][0]:
                stack[-1][2] = None
            continue
        if not stack:
            continue
        top = stack[-1]
        if not top[0]:
            continue                                # scalar inside an array
        if top[2] is None:
            if kind == "str":
                top[2] = _junescape(val)
            continue
        key, top[2] = top[2], None
        rec = top[3]
        if rec is not None:
            f = _JSON_FIELDS.get(_hkey(key))
            if f and not (kind == "lit" and val == "null"):
                rec[f] = _junescape(val) if kind == "str" else val


def _text_chunks(raw, encoding: str, progress=None, cancelled=None):
    dec = codecs.getincrementaldecoder(encoding)(errors="replace")
    first = True
    while True:
        b = raw.read(READ_CHUNK)
        if cancelled and cancelled():
            raise ImportCancelled()
        if progress:
            progress(done=raw.n)
        if not b:
            tail = dec.decode(b"", final=True)
            if tail:
                yield tail
            return
        s = dec.decode(b)
        if first:
            s = s.lstrip("\ufeff")
            first = False
        if s:
            yield s


# --------------------------------------------------------------------------------------------- import
def _stage_rows(con, rows: list):
    con.executemany("INSERT INTO temp.stage(md5, sha1, sha256, label) VALUES (?,?,?,?)", rows)


def _label(*parts) -> str | None:
    s = " ".join(str(p).strip() for p in parts if p is not None and str(p).strip())
    return s[:LABEL_MAX] if s else None


def _stage_text(con, raw, fmt: str, info: dict, st: _Stats, progress, cancelled):
    enc = info.get("encoding") or "utf-8"
    text = io.TextIOWrapper(io.BufferedReader(raw, READ_CHUNK), encoding=enc, errors="replace", newline="")
    batch: list = []
    lineno = 0

    def flush():
        if batch:
            _stage_rows(con, batch)
            batch.clear()
        if cancelled and cancelled():
            raise ImportCancelled()
        if progress:
            progress(done=raw.n)

    if fmt == "plain":
        for line in text:
            lineno += 1
            s = line.strip().lstrip("\ufeff")
            if not s or s.startswith("#"):
                continue
            st.rows += 1
            m = _PLAIN_RE.match(s)
            h = norm_hash(m.group(1)) if m else None
            if h is None:
                if m:
                    st.invalid_fields += 1
                st.bad(f"line {lineno}", s)
                continue
            a = algo_of(h)
            lab = _label(m.group(2)) if m.group(2) else None
            batch.append((h if a == "md5" else None, h if a == "sha1" else None, h if a == "sha256" else None, lab))
            st.staged += 1
            if len(batch) >= BATCH:
                flush()
        flush()
        return

    # delimited formats (csv / nsrl_legacy / hashdeep)
    cols = info["columns"]
    delim = info.get("delimiter") or ","
    hdr_seen = False
    for line in text:                       # skip to (and past) the header line
        lineno += 1
        s = line.strip().lstrip("\ufeff")
        if fmt == "hashdeep":
            if s.startswith("%%%%") and "," in s:
                hdr_seen = True
                break
            continue
        if not s or s.startswith("#"):
            continue
        hdr_seen = True
        break
    if not hdr_seen:
        raise ValueError("Header line not found")
    reader = csv.reader(text, delimiter=delim)
    hash_cols = cols["hash"]
    li, ci = cols["label"], cols["category"]
    joined_label = fmt == "hashdeep" and li is not None and li == len(cols["keys"]) - 1
    try:
        for row in reader:
            ln = lineno + reader.line_num
            if not row or (len(row) == 1 and not row[0].strip()):
                continue
            first = row[0].lstrip()
            if first.startswith("#") or (fmt == "hashdeep" and first.startswith("%%%%")):
                continue
            st.rows += 1
            vals = {"md5": None, "sha1": None, "sha256": None}
            for idx, a in hash_cols:
                raw_v = row[idx] if idx < len(row) else ""
                if not raw_v.strip():
                    continue
                h = norm_hash(raw_v, None if a == "any" else a)
                if h is None:
                    st.invalid_fields += 1
                    continue
                k = algo_of(h)
                if vals[k] is None:
                    vals[k] = h
            if not (vals["md5"] or vals["sha1"] or vals["sha256"]):
                st.bad(f"line {ln}", delim.join(row))
                continue
            name = None
            if li is not None and li < len(row):
                name = delim.join(row[li:]) if joined_label else row[li]
            cat = row[ci] if ci is not None and ci < len(row) and row[ci].strip() else None
            lab = _label(name, f"[Category {cat.strip()}]" if cat else None)
            batch.append((vals["md5"], vals["sha1"], vals["sha256"], lab))
            st.staged += 1
            if len(batch) >= BATCH:
                flush()
    except csv.Error as e:
        raise ValueError(f"Malformed delimited text near line {lineno + reader.line_num}: {e}")
    flush()


def _stage_json(con, raw, info: dict, st: _Stats, progress, cancelled):
    batch: list = []
    for rec in iter_json_records(json_tokens(_text_chunks(raw, info.get("encoding") or "utf-8", progress,
                                                          cancelled))):
        if not any(k in rec for k in ("md5", "sha1", "sha256")):
            continue                     # objects without hash fields (cases, contacts, ...) are not records
        st.rows += 1
        vals = {}
        for a in ("md5", "sha1", "sha256"):
            v = rec.get(a)
            if v is None or not str(v).strip():
                vals[a] = None
                continue
            h = norm_hash(v, a)
            if h is None:
                st.invalid_fields += 1
            vals[a] = h
        if not (vals["md5"] or vals["sha1"] or vals["sha256"]):
            st.bad(f"record {st.rows}", json.dumps({k: rec.get(k) for k in ("md5", "sha1", "sha256")}))
            continue
        cat = rec.get("category")
        lab = f"Category {str(cat).strip()}"[:LABEL_MAX] if cat is not None and str(cat).strip() else None
        batch.append((vals["md5"], vals["sha1"], vals["sha256"], lab))
        st.staged += 1
        if len(batch) >= BATCH:
            _stage_rows(con, batch)
            batch.clear()
    if batch:
        _stage_rows(con, batch)


def _sql_hash(col: str, algo: str) -> str:
    n = ALGO_LEN[algo]
    t = f"trim({col})"
    return (f"(CASE WHEN typeof({col})='blob' AND length({col})={n // 2} AND hex({col}) GLOB '*[^0]*' "
            f"THEN lower(hex({col})) "
            f"WHEN typeof({col})='text' AND length({t})={n} AND lower({t}) NOT GLOB '*[^0-9a-f]*' "
            f"AND {t} GLOB '*[^0]*' THEN lower({t}) END)")


def _present(col: str) -> str:
    return f"({col} IS NOT NULL AND (typeof({col})<>'text' OR trim({col})<>''))"


def _stage_sqlite(con, info: dict, st: _Stats, progress, cancelled):
    """Read the hash table of the SQLite file attached as 'src' (NSRL RDSv3 FILE) in SQL, in rowid chunks."""
    q = lambda n: '"' + n.replace('"', '""') + '"'  # noqa: E731
    tbl = "src." + q(info["table"])
    cols = {a: q(c) for c, a in info["hash_columns"]}
    exprs = {a: (_sql_hash(cols[a], a) if a in cols else "NULL") for a in ("md5", "sha1", "sha256")}
    lab = f"substr(CAST({q(info['label_column'])} AS TEXT), 1, {LABEL_MAX})" if info.get("label_column") \
        else "NULL"
    bad = " + ".join(f"(CASE WHEN {_present(cols[a])} AND {exprs[a]} IS NULL THEN 1 ELSE 0 END)"
                     for a in cols) or "0"
    con.execute("CREATE TEMP TABLE IF NOT EXISTS stage_all(md5 TEXT, sha1 TEXT, sha256 TEXT, label TEXT, bad INT)")
    sel = f"SELECT {exprs['md5']}, {exprs['sha1']}, {exprs['sha256']}, {lab}, {bad} FROM {tbl}"
    hi = None
    if info.get("type") == "table":
        try:
            hi = con.execute(f"SELECT MAX(rowid) FROM {tbl}").fetchone()[0]
        except sqlite3.OperationalError:
            hi = None                         # WITHOUT ROWID table
    if hi:
        step, lo = 500_000, 0
        if progress:
            progress(phase="reading", done=0, total=int(hi))
        while lo < hi:
            con.execute(f"INSERT INTO temp.stage_all {sel} WHERE rowid > ? AND rowid <= ?", (lo, lo + step))
            lo += step
            if cancelled and cancelled():
                raise ImportCancelled()
            if progress:
                progress(done=min(lo, int(hi)))
    else:
        if progress:
            progress(phase="reading", done=0, total=0)
        con.execute(f"INSERT INTO temp.stage_all {sel}")
    r = con.execute("SELECT COUNT(*), COALESCE(SUM(md5 IS NULL AND sha1 IS NULL AND sha256 IS NULL),0), "
                    "COALESCE(SUM(bad),0) FROM temp.stage_all").fetchone()
    st.rows, st.invalid_rows, st.invalid_fields = r[0], r[1], r[2]
    st.staged = st.rows - st.invalid_rows
    if st.invalid_rows:
        st.examples = [{"at": "row", "text": "row without any valid md5/sha1/sha256 value"}]
    con.execute("INSERT INTO temp.stage(md5, sha1, sha256, label) SELECT md5, sha1, sha256, label "
                "FROM temp.stage_all WHERE md5 IS NOT NULL OR sha1 IS NOT NULL OR sha256 IS NOT NULL")
    con.execute("DROP TABLE temp.stage_all")


def import_file(path: str, name: str, category: str, description: str | None = None, actor: str | None = None,
                progress=None, cancelled=None) -> dict:
    """Import a hash set file into the library (synchronous; used by the import job). Returns the new set (dict)
    with 'stats'. Raises ValueError for invalid input / unrecognised files, ImportCancelled when cancelled."""
    path = os.path.abspath(str(path or ""))
    name = str(name or "").strip()
    if not name:
        raise ValueError("name is required")
    if category not in CATEGORIES:
        raise ValueError(f"category must be one of {', '.join(CATEGORIES)}")
    if not os.path.isfile(path):
        raise ValueError(f"File not found: {path}")
    if os.path.exists(library_path()) and os.path.samefile(path, library_path()):
        raise ValueError("The hash-set library itself cannot be imported")
    t0 = time.time()
    st0 = os.stat(path)
    if progress:
        progress(phase="detecting", done=0, total=st0.st_size)
    fmt, info = detect_format(path)
    uid = str(uuid.uuid4())
    stats = _Stats()
    con = connect()
    try:
        con.execute("PRAGMA temp_store=FILE")
        con.execute("PRAGMA temp.cache_size=-131072")
        con.execute("CREATE TEMP TABLE stage(md5 TEXT, sha1 TEXT, sha256 TEXT, label TEXT)")
        if fmt in ("nsrl_rdsv3", "sqlite"):        # ATTACH is not allowed inside a transaction
            con.execute("ATTACH DATABASE ? AS src", (file_uri(path, mode="ro", immutable=1),))
        con.execute("BEGIN")
        try:
            if fmt in ("nsrl_rdsv3", "sqlite"):
                if progress:
                    progress(phase="hashing source", done=0, total=st0.st_size)
                sha, nbytes = file_sha256(path, progress, cancelled)
                _stage_sqlite(con, info, stats, progress, cancelled)
            else:
                if progress:
                    progress(phase="reading", done=0, total=st0.st_size)
                with open(path, "rb") as f:
                    raw = _HashingRaw(f)
                    if fmt in ("vics_json", "caid_json", "json"):
                        _stage_json(con, raw, info, stats, progress, cancelled)
                    else:
                        _stage_text(con, raw, fmt, info, stats, progress, cancelled)
                    raw.drain()
                    sha, nbytes = raw.h.hexdigest(), raw.n
            st1 = os.stat(path)
            if (st1.st_size, st1.st_mtime_ns) != (st0.st_size, st0.st_mtime_ns) or nbytes != st0.st_size:
                raise ValueError("The source file changed while it was being imported - import aborted")
            if stats.staged == 0:
                raise ValueError(f"No valid hashes found ({stats.rows} records read, {stats.invalid_rows} invalid; "
                                 f"format detected: {fmt})")
            if cancelled and cancelled():
                raise ImportCancelled()
            if progress:
                progress(phase="de-duplicating and indexing", done=0, total=0)
            if not _WRITE_LOCK.acquire(timeout=3600):
                raise RuntimeError("Timed out waiting for the hash-set library")
            try:
                if cancelled:
                    con.set_progress_handler(lambda: 1 if cancelled() else 0, 100000)
                n = con.execute("INSERT INTO main.entries(set_uid, md5, sha1, sha256, label) "
                                "SELECT ?, md5, sha1, sha256, MIN(label) FROM temp.stage "
                                "GROUP BY md5, sha1, sha256", (uid,)).rowcount
                con.set_progress_handler(None, 0)
                c = con.execute("SELECT COUNT(md5), COUNT(sha1), COUNT(sha256), "
                                "SUM(md5 IN (?) OR sha1 IN (?) OR sha256 IN (?)) FROM main.entries WHERE set_uid=?",
                                (*sorted(EMPTY_HASHES, key=len), uid)).fetchone()
                sd = stats.as_dict()
                sd.update({"entries": n, "duplicates": stats.staged - n, "md5": c[0], "sha1": c[1], "sha256": c[2],
                           "empty_content_hashes": c[3] or 0, "seconds": round(time.time() - t0, 2)})
                if fmt in ("nsrl_rdsv3", "sqlite"):
                    sd["table"] = info["table"]
                now = time.time()
                con.execute("INSERT INTO sets(uid, name, category, description, source_file, source_sha256, "
                            "imported_at, entry_count, format, source_size, source_mtime, imported_by, stats, "
                            "tool_version) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (uid, name, category, description, path, sha, now, n, fmt, st0.st_size, st0.st_mtime,
                             actor, json.dumps(sd), TOOL_VERSION))
                con.execute("INSERT INTO audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
                            (now, actor, "hashset.import", uid, json.dumps(
                                {"name": name, "category": category, "source_file": path, "source_sha256": sha,
                                 "source_size": st0.st_size, "format": fmt, "entries": n,
                                 "stats": {k: v for k, v in sd.items() if k != "invalid_examples"}})))
                con.execute("COMMIT")
            finally:
                _WRITE_LOCK.release()
        except BaseException:
            try:
                con.set_progress_handler(None, 0)
                con.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        for sql in ("DROP TABLE IF EXISTS temp.stage", "DETACH DATABASE src"):
            try:
                con.execute(sql)
            except sqlite3.Error:
                pass
        _checkpoint(con)
        r = con.execute("SELECT * FROM sets WHERE uid=?", (uid,)).fetchone()
        return set_out(r)
    except sqlite3.OperationalError as e:
        if "interrupted" in str(e) and cancelled and cancelled():
            raise ImportCancelled()
        raise
    finally:
        con.close()


# --------------------------------------------------------------------------------------------- import jobs
class _Job:
    def __init__(self, params: dict):
        self.id = uuid.uuid4().hex[:16]
        self.kind = "hashset.import"
        self.status = "queued"
        self.phase = None
        self.done = 0
        self.total = 0
        self.message = None
        self.params = params
        self.result = None
        self.started_at = None
        self.finished_at = None
        self.cancel = threading.Event()
        self._last = 0.0

    def out(self) -> dict:
        return {"id": self.id, "kind": self.kind, "status": self.status, "phase": self.phase, "done": self.done,
                "total": self.total, "message": self.message, "params": dict(self.params), "result": self.result,
                "started_at": _iso(self.started_at), "finished_at": _iso(self.finished_at)}


_JOBS: "OrderedDict[str, _Job]" = OrderedDict()
_JOBS_LOCK = threading.Lock()
_JOBS_MAX = 50


def start_import(path: str, name: str, category: str, description: str | None = None,
                 actor: str | None = None) -> dict:
    """Validate and start a background import. Returns the job (dict). Raises ValueError on invalid input."""
    path = os.path.abspath(str(path or "").strip().strip('"'))
    name = str(name or "").strip()
    if not name:
        raise ValueError("name is required")
    if category not in CATEGORIES:
        raise ValueError(f"category must be one of {', '.join(CATEGORIES)}")
    if not os.path.isfile(path):
        raise ValueError(f"File not found: {path}")
    detect_format(path)                    # fail fast on unsupported files (400 instead of a failed job)
    job = _Job({"path": path, "name": name, "category": category, "description": description, "actor": actor})
    with _JOBS_LOCK:
        _JOBS[job.id] = job
        while len(_JOBS) > _JOBS_MAX:
            old = next(iter(_JOBS))
            if _JOBS[old].status in ("queued", "running"):
                break
            _JOBS.popitem(last=False)

    def progress(phase=None, done=None, total=None, message=None):
        if phase is not None:
            job.phase = phase
        if done is not None:
            job.done = int(done)
        if total is not None:
            job.total = int(total)
        if message is not None:
            job.message = message

    def run():
        job.status, job.started_at = "running", time.time()
        try:
            res = import_file(path, name, category, description, actor, progress=progress,
                              cancelled=job.cancel.is_set)
            job.result = res
            job.done = job.total = res["source_size"] or 0
            job.status, job.phase = "done", "done"
            job.message = f"Imported {res['entry_count']:,} hashes into '{name}'"
        except ImportCancelled:
            job.status, job.phase, job.message = "cancelled", "cancelled", "Cancelled by user"
        except ValueError as e:
            job.status, job.message = "failed", str(e)
        except Exception as e:  # noqa: BLE001
            job.status, job.message = "failed", f"{type(e).__name__}: {e}"
            job.result = {"traceback": traceback.format_exc()[-4000:]}
        finally:
            job.finished_at = time.time()

    threading.Thread(target=run, name=f"hashset-import-{job.id}", daemon=True).start()
    return job.out()


def get_job(job_id: str) -> dict | None:
    with _JOBS_LOCK:
        j = _JOBS.get(job_id)
    return j.out() if j else None


def list_jobs() -> list[dict]:
    with _JOBS_LOCK:
        jobs = list(_JOBS.values())
    return [j.out() for j in reversed(jobs)]


def cancel_job(job_id: str) -> dict | None:
    with _JOBS_LOCK:
        j = _JOBS.get(job_id)
    if j is None:
        return None
    if j.status in ("queued", "running"):
        j.cancel.set()
        j.message = "Cancellation requested"
    return j.out()


def wait_job(job_id: str, timeout: float = 120.0) -> dict | None:
    """Test/CLI helper: block until the job has finished."""
    end = time.time() + timeout
    while time.time() < end:
        j = get_job(job_id)
        if j is None or j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.05)
    return get_job(job_id)
