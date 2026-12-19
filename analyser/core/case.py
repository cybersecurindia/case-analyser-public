"""Case folder: create / open / list. A case is fully self-contained.

<workspace>/<slug>.case/
    case.db         SQLite (schema.sql), WAL mode
    store/          CAS pack files (natives, thumbnails)
    exports/        generated exports
    manifest.json   tool version, created, per-evidence manifest hashes
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from importlib import resources

from . import audit_chain
from .cas import CAS
from .version import TOOL_NAME, TOOL_VERSION  # single source: analyser/core/version.py (docs/RELEASE.md)
SCHEMA_VERSION = 3
CASE_SUFFIX = ".case"


def slugify(name: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-.")
    return s[:60] or "case"


def connect(db_path: str, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        uri = "file:" + db_path.replace("\\", "/") + "?mode=ro"
        con = sqlite3.connect(uri, uri=True, check_same_thread=False, timeout=30)
    else:
        con = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA foreign_keys=ON")
    if not readonly:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA cache_size=-65536")  # 64 MiB
    con.execute("PRAGMA temp_store=MEMORY")
    return con


_SCHEMA_OK: set[str] = set()


def _schema_text() -> tuple[str, str]:
    """schema.sql plus every schema_<feature>.sql (idempotent statements only), and a version stamp."""
    import hashlib
    d = resources.files("analyser.core")
    names = ["schema.sql"] + sorted(f.name for f in d.iterdir() if f.name.startswith("schema_") and f.name.endswith(".sql"))
    text = "\n".join(d.joinpath(n).read_text(encoding="utf-8") for n in names)
    return text, f"{SCHEMA_VERSION}:{hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]}"


def _add_missing_columns(con, schema_text: str) -> list[str]:
    """Add columns that the current schema defines but an older case's table lacks (ALTER TABLE ADD COLUMN).

    The reference column list comes from building the schema in an in-memory database. Only plain columns are added
    (SQLite cannot add PRIMARY KEY / UNIQUE columns); a NOT NULL column is added with its default, or as nullable
    when it has none. Virtual (FTS) tables and tables the case does not have are skipped. Returns 'table.column'."""
    ref = sqlite3.connect(":memory:")
    added: list[str] = []
    try:
        try:
            from . import fts_tokenizer  # noqa: F401  - custom tokenizer must be registered for FTS tables
        except Exception:  # noqa: BLE001
            pass
        try:
            ref.executescript(schema_text)
        except sqlite3.Error:
            return added   # unparsable in isolation (e.g. needs a custom tokenizer): skip the column check
        tables = [r[0] for r in ref.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND sql NOT LIKE 'CREATE VIRTUAL%' "
            "AND name NOT LIKE 'sqlite_%'")]
        for t in tables:
            have = {r[1] for r in con.execute(f'PRAGMA table_info("{t}")')}
            if not have:
                continue
            for cid, name, ctype, notnull, dflt, pk in ref.execute(f'PRAGMA table_info("{t}")'):
                if name in have or pk:
                    continue
                col = f'"{name}" {ctype or ""}'.rstrip()
                if dflt is not None:
                    col += f" DEFAULT {dflt}"
                    if notnull:
                        col += " NOT NULL"
                try:
                    con.execute(f'ALTER TABLE "{t}" ADD COLUMN {col}')
                    added.append(f"{t}.{name}")
                except sqlite3.Error:
                    continue
    finally:
        ref.close()
    return added


def ensure_schema(db_path: str) -> None:
    """Upgrade an existing case database to the current schema (idempotent, once per process)."""
    key = os.path.normcase(os.path.abspath(db_path))
    if key in _SCHEMA_OK:
        return
    text, stamp = _schema_text()
    con = connect(db_path)
    try:
        r = con.execute("SELECT value FROM case_info WHERE key='schema_stamp'").fetchone()
        if r is None or r[0] != stamp:
            ro = con.execute("SELECT value FROM case_info WHERE key='read_only'").fetchone()
            con.executescript(text)
            _add_missing_columns(con, text)   # CREATE TABLE IF NOT EXISTS does not add columns to older tables
            con.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
            con.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES ('schema_stamp', ?)", (stamp,))
            con.commit()
            del ro
        # Indic-script tokenizer for full-text search (rebuilds old indexes once; derived data only)
        from .fts_tokenizer import migrate as _fts_migrate, needs_migration as _fts_needs
        if _fts_needs(con):
            con.commit()
            _fts_migrate(con)
    finally:
        con.close()
    _SCHEMA_OK.add(key)
    audit_chain.open_check(db_path)   # seal pending audit rows + verify the hash chain (once per process)


class Case:
    def __init__(self, path: str, readonly: bool = False):
        self.path = os.path.abspath(path)
        self.db_path = os.path.join(self.path, "case.db")
        if not os.path.exists(self.db_path):
            raise FileNotFoundError(f"Not a case folder: {self.path}")
        if not readonly:
            ensure_schema(self.db_path)
        self.db = connect(self.db_path, readonly=readonly)
        self.cas = CAS(os.path.join(self.path, "store"), self.db)

    # ----------------------------------------------------------- lifecycle
    @classmethod
    def create(cls, workspace: str, name: str, description: str = "", examiner: str = "") -> "Case":
        os.makedirs(workspace, exist_ok=True)
        base = slugify(name)
        path = os.path.join(workspace, base + CASE_SUFFIX)
        i = 2
        while os.path.exists(path):
            path = os.path.join(workspace, f"{base}-{i}{CASE_SUFFIX}")
            i += 1
        os.makedirs(os.path.join(path, "store"))
        os.makedirs(os.path.join(path, "exports"))
        con = connect(os.path.join(path, "case.db"))
        schema, stamp = _schema_text()
        con.executescript(schema)
        con.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
        con.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES ('schema_stamp', ?)", (stamp,))
        now = time.time()
        con.executemany(
            "INSERT INTO case_info(key, value) VALUES (?,?)",
            [("name", name), ("description", description), ("examiner", examiner),
             ("created_at", str(now)), ("tool", TOOL_NAME), ("tool_version", TOOL_VERSION),
             ("timezone", "UTC")],
        )
        con.commit()
        con.close()
        case = cls(path)
        case.audit("case.create", actor=examiner, target=name)
        case.db.commit()
        case.write_manifest()
        return case

    def close(self):
        try:
            self.db.close()
        except Exception:
            pass

    @property
    def id(self) -> str:
        return os.path.basename(self.path)[: -len(CASE_SUFFIX)]

    # ------------------------------------------------------------ metadata
    def info(self) -> dict:
        return {r["key"]: r["value"] for r in self.db.execute("SELECT key, value FROM case_info")}

    def set_info(self, key: str, value: str):
        self.db.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES (?,?)", (key, value))

    def audit(self, action: str, actor: str | None = None, target: str | None = None, detail: dict | None = None):
        self.db.execute(
            "INSERT INTO audit(at, actor, action, target, detail) VALUES (?,?,?,?,?)",
            (time.time(), actor, action, target, json.dumps(detail) if detail else None),
        )
        audit_chain.safe_seal(self.db)   # same transaction: the row is hash-chained when it is committed

    def custodian_id(self, name: str | None) -> int | None:
        if not name:
            return None
        self.db.execute("INSERT OR IGNORE INTO custodians(name) VALUES (?)", (name,))
        return self.db.execute("SELECT id FROM custodians WHERE name=?", (name,)).fetchone()[0]

    # ---------------------------------------------------------------- jobs
    def job_create(self, kind: str, params: dict | None = None) -> int:
        cur = self.db.execute(
            "INSERT INTO jobs(kind, status, params) VALUES (?, 'queued', ?)",
            (kind, json.dumps(params or {})),
        )
        self.db.commit()
        return cur.lastrowid

    def job_update(self, job_id: int, commit: bool = True, **fields):
        allowed = {"status", "phase", "done", "total", "message", "result", "started_at", "finished_at", "pid"}
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed:
                raise ValueError(k)
            if k == "result" and not isinstance(v, (str, type(None))):
                v = json.dumps(v)
            sets.append(f"{k}=?")
            vals.append(v)
        vals.append(job_id)
        self.db.execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", vals)
        if commit:
            self.db.commit()

    # ------------------------------------------------------------ manifest
    def write_manifest(self):
        self.cas.sync()
        ev = [dict(r) for r in self.db.execute(
            "SELECT id, label, source_root, added_at, status, item_count, total_bytes, manifest_sha256 FROM evidence")]
        packs = {}
        store = os.path.join(self.path, "store")
        for f in sorted(os.listdir(store)):
            if f.endswith(".dat"):
                packs[f] = os.path.getsize(os.path.join(store, f))
        m = {"tool": TOOL_NAME, "tool_version": TOOL_VERSION, "case": self.info(),
             "evidence": ev, "packs": packs, "written_at": time.time()}
        try:   # anchors (docs/validation): audit chain head + incremental SHA-256 of the append-only pack files
            m.update(audit_chain.manifest_anchors(self))
        except Exception as e:  # noqa: BLE001 - the manifest itself must still be written
            m["anchor_error"] = f"{type(e).__name__}: {e}"
        tmp = os.path.join(self.path, "manifest.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(m, f, indent=2)
        os.replace(tmp, os.path.join(self.path, "manifest.json"))


def list_cases(workspace: str) -> list[dict]:
    out = []
    if not os.path.isdir(workspace):
        return out
    for d in sorted(os.listdir(workspace)):
        p = os.path.join(workspace, d)
        if d.endswith(CASE_SUFFIX) and os.path.exists(os.path.join(p, "case.db")):
            try:
                c = Case(p, readonly=True)
                info = c.info()
                n, b = c.db.execute(
                    "SELECT COUNT(*), COALESCE(SUM(size),0) FROM items WHERE is_dir=0").fetchone()
                out.append({"id": c.id, "name": info.get("name", c.id), "description": info.get("description", ""),
                            "examiner": info.get("examiner", ""), "created_at": float(info.get("created_at", 0)),
                            "items": n, "bytes": b, "path": p})
                c.close()
            except Exception as e:  # corrupt / locked
                out.append({"id": d[: -len(CASE_SUFFIX)], "name": d, "error": str(e), "path": p})
    return out
