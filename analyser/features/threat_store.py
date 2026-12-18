"""Threat library store ``<data_dir>/threat.db`` (docs/validation/threat.md): YARA / Sigma rule sets with versions
and IOC lists, shared by every case on this workstation (like hash sets and watch lists).

Rule-set versions are immutable: every import that changes the files creates version n+1 holding the full rule
text, per-file SHA-256 and the set SHA-256 (over sorted ``name\\tsha256`` lines). Case hits record set uid, version
and SHA-256, so a hit can always be traced to the exact rule text that produced it.

Tables::

    meta(key, value)                       settings: auto_yara / auto_sigma / auto_ioc / auto_entropy, limits
    rulesets(uid, kind yara|sigma, name, description, enabled, current_version, auto_tag, created_*, updated_*)
    ruleset_versions(id, ruleset_uid, version, sha256, files JSON, rule_count, rules JSON, problems JSON,
                     engine, origin, imported_at, imported_by)          UNIQUE(ruleset_uid, version)
    ioc_lists(uid, name, description, source, enabled, auto_tag, created_*, updated_*)
    ioc_indicators(id, list_uid, type, value, display, context, ref, labels, added_at)  UNIQUE(list_uid, type, value)
    ioc_imports(id, list_uid, at, actor, format, origin, sha256, added, duplicates, invalid, detail)
    audit(id, at, actor, action, target, detail)
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS rulesets (
  uid TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, description TEXT,
  enabled INTEGER NOT NULL DEFAULT 1, current_version INTEGER, auto_tag TEXT,
  created_at REAL, created_by TEXT, updated_at REAL, updated_by TEXT
);
CREATE TABLE IF NOT EXISTS ruleset_versions (
  id INTEGER PRIMARY KEY, ruleset_uid TEXT NOT NULL, version INTEGER NOT NULL, sha256 TEXT NOT NULL,
  files TEXT NOT NULL,            -- JSON {name: text}
  file_hashes TEXT,               -- JSON {name: sha256}
  rule_count INTEGER NOT NULL DEFAULT 0, rules TEXT, problems TEXT, engine TEXT, origin TEXT,
  imported_at REAL, imported_by TEXT,
  UNIQUE (ruleset_uid, version)
);
CREATE TABLE IF NOT EXISTS ioc_lists (
  uid TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT, source TEXT,
  enabled INTEGER NOT NULL DEFAULT 1, auto_tag TEXT,
  created_at REAL, created_by TEXT, updated_at REAL, updated_by TEXT
);
CREATE TABLE IF NOT EXISTS ioc_indicators (
  id INTEGER PRIMARY KEY, list_uid TEXT NOT NULL, type TEXT NOT NULL, value TEXT NOT NULL, display TEXT,
  context TEXT, ref TEXT, labels TEXT, added_at REAL,
  UNIQUE (list_uid, type, value)
);
CREATE INDEX IF NOT EXISTS ix_ioc_value ON ioc_indicators(type, value);
CREATE TABLE IF NOT EXISTS ioc_imports (
  id INTEGER PRIMARY KEY, list_uid TEXT, at REAL, actor TEXT, format TEXT, origin TEXT, sha256 TEXT,
  added INTEGER, duplicates INTEGER, invalid INTEGER, detail TEXT
);
CREATE TABLE IF NOT EXISTS audit (
  id INTEGER PRIMARY KEY, at REAL NOT NULL, actor TEXT, action TEXT NOT NULL, target TEXT, detail TEXT
);
"""
DEFAULTS = {"auto_yara": "0", "auto_sigma": "1", "auto_ioc": "1", "auto_entropy": "0",
            "yara_max_mb": "64", "entropy_threshold": "7.5"}
WRITE_LOCK = threading.RLock()
_OK: set[str] = set()


def store_path() -> str:
    from analyser.runtime import data_dir
    return os.path.join(data_dir(), "threat.db")


def connect() -> sqlite3.Connection:
    path = store_path()
    key = os.path.normcase(os.path.abspath(path))
    if key not in _OK or not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        c = sqlite3.connect(path, timeout=60, isolation_level=None)
        try:
            c.execute("PRAGMA busy_timeout=60000")
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
            for k, v in DEFAULTS.items():
                c.execute("INSERT OR IGNORE INTO meta(key, value) VALUES (?,?)", (k, v))
        finally:
            c.close()
        _OK.add(key)
    con = sqlite3.connect(path, timeout=60, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=60000")
    return con


class tx:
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


def audit(con, action: str, actor: str | None, target: str | None, detail: dict | None = None):
    con.execute("INSERT INTO audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
                (time.time(), actor, action, target, json.dumps(detail, default=str) if detail else None))


def settings(con) -> dict:
    m = {r[0]: r[1] for r in con.execute("SELECT key, value FROM meta")}
    m = {**DEFAULTS, **m}
    return {"auto_yara": m["auto_yara"] == "1", "auto_sigma": m["auto_sigma"] == "1",
            "auto_ioc": m["auto_ioc"] == "1", "auto_entropy": m["auto_entropy"] == "1",
            "yara_max_mb": float(m["yara_max_mb"]), "entropy_threshold": float(m["entropy_threshold"])}


def set_setting(con, key: str, value):
    con.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?,?)", (key, str(value)))
