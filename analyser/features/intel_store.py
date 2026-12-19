"""Shared cross-case intelligence store ``<data_dir>/intel.db`` (docs/validation/intel.md).

One store per workstation, shared by every case the examiner processes or opens on it. It holds STRONG IDENTIFIERS
only (phone numbers, email addresses, IBANs, card numbers, UPI IDs, crypto wallets, IMEI, Aadhaar, PAN, vehicle
registrations, device / USB serials, optionally public IP addresses) with, per case: item count, first / last seen
and custodian names. It never holds evidence content, file names, paths inside evidence or text.

Data minimisation
-----------------
* Card numbers (PAN), Aadhaar numbers and Aadhaar virtual IDs are never stored in full: the store keeps a keyed hash
  ``HMAC-SHA256(store_key, "<type>:<normalised value>")`` and the last four digits. The store key is a random
  256-bit secret created with the store (``meta.hash_key``); hashes from different stores are not comparable, which
  is intended (a later server mode shares ONE store and therefore one key).
* Watch-list entries of those kinds are stored the same way (hash + last 4).
* A case contributes identifiers only while it is shared (opt-in per case). Unregistering deletes its identifiers;
  the case row is kept (name, share = 0, who / when) so the choice is remembered and audited.

Server mode later: every function here goes through ``connect()``; a server deployment replaces this module's
storage (same function signatures) - callers never open intel.db themselves.

Tables::

    meta(key, value)
    cases(case_key PK, origin_key, case_id, name, path, created_at, share, share_set_by, share_set_at,
          registered_at, indexed_at, identifiers, read_only, portable, tool_version)
    idents(case_key, type, key, display, last4, items, first_seen, last_seen, custodians)   PK(case_key, type, key)
    watchlists(uid PK, name, category, priority, source, reference, description, active, expires_at,
               tag_name, folder_name, significance, created_at, created_by, updated_at, updated_by)
    wl_entries(id PK, list_uid, kind, value, key, last4, person, note, priority, expires_at, active,
               created_at, created_by)
    wl_runs(id PK, case_key, case_name, at, trigger, actor, entries, hits, detail)
    wl_hits(id PK, run_id, list_uid, entry_id, case_key, case_name, kind, matched, items, item_ids,
            first_at, last_at, actions)                                            UNIQUE(entry_id, case_key, matched)
    audit(id, at, actor, action, target, detail)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time
import uuid

from analyser.core.case import TOOL_VERSION

SCHEMA_VERSION = "1"

#: Identifier types kept in the store -> human label. Values are normalised by analyser.extract (entities / pii_in).
TYPES: dict[str, str] = {
    "phone": "Phone number", "email": "Email address", "iban": "IBAN", "card": "Card number", "upi": "UPI ID",
    "btc": "Bitcoin address", "eth": "Ethereum address", "imei": "IMEI", "aadhaar": "Aadhaar number",
    "aadhaar_vid": "Aadhaar virtual ID", "pan": "PAN (income tax)", "vehicle": "Vehicle registration",
    "device_serial": "Device serial", "usb_serial": "USB device serial", "ip": "IP address",
    "remote_id": "Remote-access tool ID",     # AnyDesk / TeamViewer / RustDesk ... (analyser/features/remote_access.py)
}
#: Never stored in full: keyed hash + last 4 digits.
HASHED = {"card", "aadhaar", "aadhaar_vid"}
#: Optional (workstation setting ``index_ip``, default off): IP addresses are weak, shared identifiers.
OPTIONAL = {"ip"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS cases (
  case_key      TEXT PRIMARY KEY,          -- audit_chain_id of the case (random, stable, travels with the case)
  origin_key    TEXT,                      -- for a portable copy: the source case's chain id (same family)
  case_id       TEXT,                      -- API id when last seen
  name          TEXT,
  path          TEXT,                      -- case folder when last seen
  created_at    REAL,
  share         INTEGER,                   -- 1 shared, 0 not shared, NULL = default
  share_set_by  TEXT,
  share_set_at  REAL,
  registered_at REAL,
  indexed_at    REAL,
  identifiers   INTEGER NOT NULL DEFAULT 0,
  read_only     INTEGER NOT NULL DEFAULT 0,
  portable      INTEGER NOT NULL DEFAULT 0,
  tool_version  TEXT
);
CREATE TABLE IF NOT EXISTS idents (
  case_key   TEXT NOT NULL,
  type       TEXT NOT NULL,
  key        TEXT NOT NULL,                -- normalised value, or 'h:' + keyed hash for HASHED types
  display    TEXT,                         -- masked for HASHED types
  last4      TEXT,
  items      INTEGER NOT NULL DEFAULT 0,
  first_seen REAL,
  last_seen  REAL,
  custodians TEXT,                         -- JSON list of custodian names
  PRIMARY KEY (case_key, type, key)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS ix_idents_key ON idents(type, key);
CREATE INDEX IF NOT EXISTS ix_idents_last4 ON idents(last4);
CREATE TABLE IF NOT EXISTS watchlists (
  uid          TEXT PRIMARY KEY,
  name         TEXT NOT NULL,
  category     TEXT,
  priority     TEXT NOT NULL DEFAULT 'medium',
  source       TEXT,
  reference    TEXT,
  description  TEXT,
  active       INTEGER NOT NULL DEFAULT 1,
  expires_at   REAL,
  tag_name     TEXT,
  folder_name  TEXT,
  significance TEXT,
  created_at   REAL,
  created_by   TEXT,
  updated_at   REAL,
  updated_by   TEXT
);
CREATE TABLE IF NOT EXISTS wl_entries (
  id         INTEGER PRIMARY KEY,
  list_uid   TEXT NOT NULL,
  kind       TEXT NOT NULL,
  value      TEXT,                         -- as entered (masked for HASHED kinds)
  key        TEXT,                         -- normalised / hashed match key, or the pattern
  last4      TEXT,
  person     TEXT,
  note       TEXT,
  priority   TEXT,
  expires_at REAL,
  active     INTEGER NOT NULL DEFAULT 1,
  created_at REAL,
  created_by TEXT
);
CREATE INDEX IF NOT EXISTS ix_wl_entries_list ON wl_entries(list_uid);
CREATE TABLE IF NOT EXISTS wl_runs (
  id        INTEGER PRIMARY KEY,
  case_key  TEXT,
  case_name TEXT,
  at        REAL,
  trigger   TEXT,
  actor     TEXT,
  entries   INTEGER,
  hits      INTEGER,
  detail    TEXT
);
CREATE TABLE IF NOT EXISTS wl_hits (
  id        INTEGER PRIMARY KEY,
  run_id    INTEGER,
  list_uid  TEXT,
  entry_id  INTEGER,
  case_key  TEXT,
  case_name TEXT,
  kind      TEXT,
  matched   TEXT,                          -- the matched value as shown (masked for HASHED kinds)
  items     INTEGER,
  item_ids  TEXT,                          -- JSON, first 200
  first_at  REAL,
  last_at   REAL,
  actions   TEXT,
  UNIQUE (entry_id, case_key, matched)
);
CREATE INDEX IF NOT EXISTS ix_wl_hits_case ON wl_hits(case_key);
CREATE TABLE IF NOT EXISTS audit (
  id     INTEGER PRIMARY KEY,
  at     REAL NOT NULL,
  actor  TEXT,
  action TEXT NOT NULL,
  target TEXT,
  detail TEXT
);
"""

_SCHEMA_OK: set[str] = set()
WRITE_LOCK = threading.RLock()


# ---------------------------------------------------------------------------------------------- connection
def store_path() -> str:
    """<data_dir>/intel.db (ANALYSER_DATA_DIR overrides data_dir; see analyser.runtime)."""
    from analyser.runtime import data_dir
    return os.path.join(data_dir(), "intel.db")


def _ensure(path: str):
    key = os.path.normcase(os.path.abspath(path))
    if key in _SCHEMA_OK and os.path.exists(path):
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    con = sqlite3.connect(path, timeout=60, isolation_level=None)
    try:
        con.execute("PRAGMA busy_timeout=60000")
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)
        con.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
        con.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('created_at', ?)", (repr(time.time()),))
        con.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('store_id', ?)", (uuid.uuid4().hex,))
        con.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('hash_key', ?)", (secrets.token_hex(32),))
    finally:
        con.close()
    _SCHEMA_OK.add(key)


def connect() -> sqlite3.Connection:
    """Store connection (autocommit; callers use ``with tx(con):`` for writes)."""
    path = store_path()
    _ensure(path)
    con = sqlite3.connect(path, timeout=60, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=60000")
    return con


class tx:
    """``with tx(con):`` - BEGIN IMMEDIATE / COMMIT (ROLLBACK on error), serialised in this process."""

    def __init__(self, con):
        self.con = con

    def __enter__(self):
        WRITE_LOCK.acquire()
        self.con.execute("BEGIN IMMEDIATE")
        return self.con

    def __exit__(self, et, ev, tb):
        try:
            self.con.execute("COMMIT" if et is None else "ROLLBACK")
        finally:
            WRITE_LOCK.release()
        return False


def meta(con, key: str, default=None):
    r = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return r[0] if r else default


def set_meta(con, key: str, value):
    con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, None if value is None else str(value)))


def audit(con, action: str, actor: str | None, target: str | None, detail: dict | None = None):
    con.execute("INSERT INTO audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
                (time.time(), actor, action, target, json.dumps(detail, default=str) if detail else None))


def settings(con) -> dict:
    return {"index_ip": meta(con, "index_ip", "0") == "1", "store_id": meta(con, "store_id"),
            "path": store_path(), "created_at": _f(meta(con, "created_at"))}


def _f(v):
    try:
        return float(v) if v is not None else None
    except ValueError:
        return None


# ---------------------------------------------------------------------------------------------- keys
def _hash_key(con) -> bytes:
    return bytes.fromhex(meta(con, "hash_key"))


def ident_key(con, typ: str, value: str, _k: dict | None = None) -> str:
    """Match key of a normalised identifier: the value itself, or 'h:' + HMAC-SHA256 for HASHED types."""
    if typ in HASHED:
        k = (_k or {}).get("k") or _hash_key(con)
        if _k is not None:
            _k["k"] = k
        return "h:" + hmac.new(k, f"{typ}:{value}".encode("utf-8"), hashlib.sha256).hexdigest()
    return value


def masked(typ: str, value: str) -> str:
    last4 = value[-4:]
    if typ == "card":
        return f"•••• •••• •••• {last4}"
    if typ == "aadhaar":
        return f"XXXX XXXX {last4}"
    if typ == "aadhaar_vid":
        return f"XXXX XXXX XXXX {last4}"
    return value


def iso(t):
    from analyser.api.util import iso as _iso
    return _iso(t)


# ---------------------------------------------------------------------------------------------- cases
def case_row(con, case_key: str):
    return con.execute("SELECT * FROM cases WHERE case_key=?", (case_key,)).fetchone()


def upsert_case(con, ident: dict):
    """Record / refresh what the store knows about a case (no identifiers)."""
    con.execute(
        "INSERT INTO cases(case_key, origin_key, case_id, name, path, created_at, read_only, portable, tool_version) "
        "VALUES (:case_key, :origin_key, :case_id, :name, :path, :created_at, :read_only, :portable, :tool_version) "
        "ON CONFLICT(case_key) DO UPDATE SET origin_key=excluded.origin_key, "
        "case_id=COALESCE(excluded.case_id, cases.case_id), name=excluded.name, path=excluded.path, "
        "created_at=excluded.created_at, read_only=excluded.read_only, portable=excluded.portable",
        {**ident, "tool_version": TOOL_VERSION})


def replace_idents(con, case_key: str, rows: list[dict]) -> int:
    con.execute("DELETE FROM idents WHERE case_key=?", (case_key,))
    con.executemany(
        "INSERT OR REPLACE INTO idents(case_key, type, key, display, last4, items, first_seen, last_seen, custodians) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        [(case_key, r["type"], r["key"], r["display"], r.get("last4"), r["items"], r.get("first_seen"),
          r.get("last_seen"), json.dumps(r.get("custodians") or [])) for r in rows])
    con.execute("UPDATE cases SET indexed_at=?, identifiers=?, registered_at=COALESCE(registered_at, ?) "
                "WHERE case_key=?", (time.time(), len(rows), time.time(), case_key))
    return len(rows)


def remove_idents(con, case_key: str) -> int:
    n = con.execute("DELETE FROM idents WHERE case_key=?", (case_key,)).rowcount
    con.execute("UPDATE cases SET indexed_at=NULL, identifiers=0, registered_at=NULL WHERE case_key=?", (case_key,))
    return n


def family(con, case_key: str, origin_key: str | None) -> set[str]:
    """The case itself, its source (portable copy) and other copies of the same source: never 'other cases'."""
    fam = {case_key}
    if origin_key:
        fam.add(origin_key)
    keys = list(fam)
    q = ",".join("?" * len(keys))
    for (k,) in con.execute(f"SELECT case_key FROM cases WHERE origin_key IN ({q}) OR case_key IN ({q})",
                            keys + keys):
        fam.add(k)
    return fam


def lookup(con, idents: list[tuple[str, str]], exclude: set[str]) -> dict[tuple[str, str], list]:
    """(type, key) -> [rows of OTHER shared cases holding it] (joined with the cases table)."""
    out: dict[tuple[str, str], list] = {}
    if not idents:
        return out
    con.execute("CREATE TEMP TABLE IF NOT EXISTS _q(type TEXT, key TEXT)")
    con.execute("DELETE FROM temp._q")
    con.executemany("INSERT INTO temp._q VALUES (?,?)", list(set(idents)))
    ex = list(exclude) or [""]
    rows = con.execute(
        f"SELECT i.*, c.name AS case_name, c.case_id, c.path, c.created_at AS case_created, c.registered_at, "
        f"c.indexed_at FROM temp._q q JOIN idents i ON i.type = q.type AND i.key = q.key "
        f"JOIN cases c ON c.case_key = i.case_key WHERE c.share = 1 AND i.case_key NOT IN "
        f"({','.join('?' * len(ex))}) ORDER BY c.created_at", ex).fetchall()
    con.execute("DELETE FROM temp._q")
    for r in rows:
        out.setdefault((r["type"], r["key"]), []).append(r)
    return out
