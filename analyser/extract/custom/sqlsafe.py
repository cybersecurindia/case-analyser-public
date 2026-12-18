"""Read-only SQL for custom SQLite artifacts.

Three independent layers, so one mistake in a layer cannot turn a definition into a write:

1. ``validate_select(sql)``: exactly one statement, starting with SELECT or WITH, with no write / schema / attach /
   pragma / extension keyword outside string literals and comments (static check: errors are shown in the editor).
2. The database is always a TEMPORARY COPY of the item, opened ``mode=ro&immutable=1`` with ``PRAGMA query_only=1``.
3. An authorizer only allows reading (SELECT, READ, FUNCTION except load_extension, recursive CTEs) and a progress
   handler enforces a wall-clock timeout.
"""
from __future__ import annotations

import re
import sqlite3
import time

# Statement-level words (VACUUM, BEGIN, REINDEX ...) are already rejected by the "must start with SELECT/WITH" rule and
# by the authorizer; listing them here would reject ordinary columns such as Android's calendar ``begin``.
FORBIDDEN = ("ATTACH", "DETACH", "PRAGMA", "INSERT", "UPDATE", "DELETE", "DROP", "CREATE", "ALTER", "LOAD_EXTENSION")
MAX_SQL = 20000


class SqlError(ValueError):
    pass


def _strip(sql: str) -> str:
    """SQL with string literals, quoted identifiers and comments replaced by spaces (keyword scan only)."""
    out, i, n = [], 0, len(sql)
    while i < n:
        c = sql[i]
        if c == "-" and sql.startswith("--", i):
            j = sql.find("\n", i)
            i = n if j < 0 else j
            out.append(" ")
        elif c == "/" and sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            if j < 0:
                raise SqlError("Unterminated /* comment")
            i = j + 2
            out.append(" ")
        elif c in "'\"`[":
            close = "]" if c == "[" else c
            j = i + 1
            while True:
                k = sql.find(close, j)
                if k < 0:
                    raise SqlError("Unterminated quoted string or identifier")
                if close != "]" and sql.startswith(close * 2, k):
                    j = k + 2
                    continue
                break
            out.append(" " if c == "'" else " _q_ ")
            i = k + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def validate_select(sql: str) -> str:
    """Return the trimmed statement or raise SqlError with a reason an examiner can act on."""
    if not isinstance(sql, str) or not sql.strip():
        raise SqlError("SQL query is empty")
    if len(sql) > MAX_SQL:
        raise SqlError(f"SQL query longer than {MAX_SQL} characters")
    s = sql.strip()
    bare = _strip(s).strip()
    while bare.endswith(";"):
        bare = bare[:-1].rstrip()
        s = s.rstrip()[:-1].rstrip() if s.rstrip().endswith(";") else s
    if ";" in bare:
        raise SqlError("Only one SQL statement is allowed (found ';' between statements)")
    first = re.match(r"\s*([A-Za-z]+)", bare)
    if not first or first.group(1).upper() not in ("SELECT", "WITH", "VALUES"):
        raise SqlError("Query must start with SELECT or WITH (read-only)")
    words = {w.upper() for w in re.findall(r"[A-Za-z_]+", bare)}
    bad = sorted(words & set(FORBIDDEN))
    if bad:
        raise SqlError(f"Not allowed in a read-only query: {', '.join(bad)}")
    if not sqlite3.complete_statement(s + "\n;"):
        raise SqlError("Incomplete SQL statement")
    return s


_ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}
_RECURSIVE = getattr(sqlite3, "SQLITE_RECURSIVE", 33)
_ALLOWED.add(_RECURSIVE)


def _authorizer(action, arg1, arg2, dbname, source):
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in ("load_extension", "readfile", "writefile",
                                                                        "edit", "fts3_tokenizer"):
        return sqlite3.SQLITE_DENY
    if action in _ALLOWED:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def open_readonly(path: str) -> sqlite3.Connection:
    import pathlib
    uri = pathlib.Path(path).as_uri() + "?mode=ro&immutable=1"
    con = sqlite3.connect(uri, uri=True, check_same_thread=False)
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    con.execute("PRAGMA query_only=1")
    return con


def run_select(con: sqlite3.Connection, sql: str, timeout: float = 30.0, max_rows: int = 200_000):
    """Yield (columns, row) for a validated SELECT under the authorizer and a wall-clock deadline."""
    sql = validate_select(sql)
    deadline = time.monotonic() + timeout
    con.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 2000)
    con.set_authorizer(_authorizer)
    try:
        try:
            cur = con.execute(sql)
        except sqlite3.OperationalError as e:
            if "interrupted" in str(e):
                raise SqlError(f"Query timed out after {timeout:g} s")
            if "not authorized" in str(e):
                raise SqlError("Query uses something that is not allowed in read-only mode")
            raise SqlError(f"SQL error: {e}")
        cols = [d[0] for d in cur.description or []]
        n = 0
        while n < max_rows:
            try:
                row = cur.fetchone()
            except sqlite3.OperationalError as e:
                if "interrupted" in str(e):
                    raise SqlError(f"Query timed out after {timeout:g} s")
                raise SqlError(f"SQL error: {e}")
            if row is None:
                break
            n += 1
            yield cols, row
    finally:
        con.set_authorizer(None)
        con.set_progress_handler(None, 0)
