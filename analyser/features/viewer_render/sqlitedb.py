"""SQLite database browsing from a private temporary copy (the case store copy is never opened for writing; the temp
copy is opened read-only/immutable and deleted when evicted from the cache)."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import threading

MAX_CELL = 2000


class SqliteView:
    def __init__(self, data: bytes):
        fd, self.path = tempfile.mkstemp(prefix="ca-view-", suffix=".sqlite")
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        uri = "file:" + self.path.replace("\\", "/").replace("?", "%3F").replace("#", "%23") + "?mode=ro&immutable=1"
        self.con = sqlite3.connect(uri, uri=True, check_same_thread=False)
        self.con.execute("PRAGMA query_only=1")
        self.lock = threading.Lock()

    def close(self):
        try:
            self.con.close()
        finally:
            try:
                os.remove(self.path)
            except OSError:
                pass

    def tables(self) -> list[dict]:
        with self.lock:
            out = []
            for name, typ, sql in self.con.execute(
                    "SELECT name, type, sql FROM sqlite_master WHERE type IN ('table','view') ORDER BY type, name"):
                try:
                    n = self.con.execute(f'SELECT COUNT(*) FROM "{name.replace(chr(34), chr(34) * 2)}"').fetchone()[0]
                except sqlite3.Error:
                    n = None
                out.append({"name": name, "type": typ, "rows": n, "sql": (sql or "")[:4000]})
            return out

    def rows(self, table: str, offset: int, limit: int) -> dict:
        with self.lock:
            names = {r[0] for r in self.con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
            if table not in names:
                raise KeyError(table)
            q = '"' + table.replace('"', '""') + '"'
            cur = self.con.execute(f"SELECT * FROM {q} LIMIT ? OFFSET ?", (limit, offset))
            cols = [d[0] for d in cur.description or []]
            rows = []
            for r in cur.fetchall():
                out = []
                for v in r:
                    if isinstance(v, bytes):
                        out.append({"blob": len(v), "hex": v[:32].hex()})
                    elif isinstance(v, str) and len(v) > MAX_CELL:
                        out.append(v[:MAX_CELL] + "…")
                    else:
                        out.append(v)
                rows.append(out)
            types = []
            try:
                types = [r[2] for r in self.con.execute(f"PRAGMA table_info({q})")]
            except sqlite3.Error:
                pass
            return {"table": table, "columns": cols, "types": types, "rows": rows, "offset": offset, "limit": limit}
