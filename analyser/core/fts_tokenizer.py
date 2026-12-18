"""Full-text tokenizer configuration for Indian (and other abugida) scripts.

SQLite FTS5 'unicode61' treats combining marks (Unicode Mn/Mc) as separators. Devanagari and the other
Indic scripts write vowel signs, viramas and nasalisation as combining marks, so a word such as
"हिसाब" was indexed as single letters ("ह", "स", "ब"): whole-word search could miss matches or match
unrelated words sharing letters. Declaring those marks as token characters keeps every word intact.
Latin behaviour is unchanged (remove_diacritics 2 still folds é→e).

`migrate(con)` rebuilds fts_items / fts_artifacts of an existing case with the new tokenizer. It copies
the stored text (the index is derived data; original items are untouched) and is recorded in case_info.
"""
from __future__ import annotations

import sqlite3
import time

# Combining marks of Indic scripts (+ ZWNJ/ZWJ used inside Indic words) and Arabic harakat (Urdu).
_RANGES = [
    (0x0900, 0x0903), (0x093A, 0x093C), (0x093E, 0x094F), (0x0951, 0x0957), (0x0962, 0x0963),   # Devanagari
    (0x0981, 0x0983), (0x09BC, 0x09BC), (0x09BE, 0x09CD), (0x09D7, 0x09D7), (0x09E2, 0x09E3),   # Bengali
    (0x0A01, 0x0A03), (0x0A3C, 0x0A3C), (0x0A3E, 0x0A51), (0x0A70, 0x0A71), (0x0A75, 0x0A75),   # Gurmukhi
    (0x0A81, 0x0A83), (0x0ABC, 0x0ABC), (0x0ABE, 0x0ACD), (0x0AE2, 0x0AE3),                     # Gujarati
    (0x0B01, 0x0B03), (0x0B3C, 0x0B3C), (0x0B3E, 0x0B57), (0x0B62, 0x0B63),                     # Odia
    (0x0B82, 0x0B82), (0x0BBE, 0x0BCD), (0x0BD7, 0x0BD7),                                       # Tamil
    (0x0C00, 0x0C04), (0x0C3C, 0x0C3C), (0x0C3E, 0x0C56), (0x0C62, 0x0C63),                     # Telugu
    (0x0C81, 0x0C83), (0x0CBC, 0x0CBC), (0x0CBE, 0x0CD6), (0x0CE2, 0x0CE3),                     # Kannada
    (0x0D00, 0x0D03), (0x0D3B, 0x0D3C), (0x0D3E, 0x0D4D), (0x0D57, 0x0D57), (0x0D62, 0x0D63),   # Malayalam
    (0x0D81, 0x0D83), (0x0DCA, 0x0DDF), (0x0DF2, 0x0DF3),                                       # Sinhala
    (0x064B, 0x065F), (0x0670, 0x0670),                                                         # Arabic marks (Urdu)
    (0x200C, 0x200D),                                                                            # ZWNJ / ZWJ
]
TOKENCHARS = "".join(chr(c) for a, b in _RANGES for c in range(a, b + 1))
TOKENIZE = f"unicode61 remove_diacritics 2 tokenchars '{TOKENCHARS}'"
MARKER = "tokenchars"

_TABLES = {
    "fts_items": ("name", "content", "meta"),
    "fts_artifacts": ("title", "body"),
}


def needs_migration(con: sqlite3.Connection) -> list[str]:
    out = []
    for t in _TABLES:
        r = con.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()
        if r and r[0] and MARKER not in r[0]:
            out.append(t)
    return out


def migrate(con: sqlite3.Connection) -> list[str]:
    """Rebuild FTS tables that still use the old tokenizer. Returns the rebuilt table names."""
    todo = needs_migration(con)
    for t in todo:
        cols = _TABLES[t]
        tmp = f"{t}__rebuild"
        t0 = time.time()
        con.execute("BEGIN IMMEDIATE")
        try:
            con.execute(f"DROP TABLE IF EXISTS {tmp}")
            con.execute(f'CREATE VIRTUAL TABLE {tmp} USING fts5({", ".join(cols)}, tokenize = "{TOKENIZE}")')
            con.execute(f"INSERT INTO {tmp}(rowid, {', '.join(cols)}) SELECT rowid, {', '.join(cols)} FROM {t}")
            con.execute(f"DROP TABLE {t}")
            con.execute(f"ALTER TABLE {tmp} RENAME TO {t}")
            con.execute("INSERT OR REPLACE INTO case_info(key, value) VALUES (?, ?)",
                        (f"fts_tokenizer_{t}", f"indic-v1 rebuilt {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} "
                                               f"in {time.time() - t0:.1f}s"))
            # the fuzzy vocabulary is derived from the index: mark it stale so it is rebuilt
            try:
                con.execute("INSERT OR REPLACE INTO fuzzy_meta(key, value) VALUES ('stale', 'tokenizer-migration')")
            except sqlite3.OperationalError:
                pass
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    return todo
