"""Indic-script tokenizer: whole-word Hindi search, and migration of cases created with the old tokenizer."""
import os
import sqlite3

from analyser.core import case as case_mod
from analyser.core.case import Case
from analyser.core.fts_tokenizer import needs_migration

HINDI = "मार्च 2024 का हिसाब (निजी) शिपमेंट सुरक्षित पहुँच गया Rajesh café"


def _vocab(con, table="fts_items"):
    con.execute(f"CREATE VIRTUAL TABLE temp.v_{table} USING fts5vocab(main, {table}, 'row')")
    return {r[0] for r in con.execute(f"SELECT term FROM temp.v_{table}")}


def test_new_case_keeps_hindi_words_whole(tmp_path):
    c = Case.create(str(tmp_path), "T")
    c.db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (1, 'n', ?, '')", (HINDI,))
    c.db.commit()
    terms = _vocab(c.db)
    assert {"हिसाब", "मार्च", "शिपमेंट", "सुरक्षित", "पहुँच", "rajesh", "cafe"} <= terms
    assert "ह" not in terms and "स" not in terms
    # a word must not match another word that merely shares letters
    c.db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (2, 'n', 'हसब', '')")
    hits = [r[0] for r in c.db.execute("SELECT rowid FROM fts_items WHERE fts_items MATCH '\"हिसाब\"'")]
    assert hits == [1]
    assert not needs_migration(c.db)


def test_old_case_is_migrated_on_open(tmp_path):
    c = Case.create(str(tmp_path), "Old")
    path, db = c.path, c.db_path
    c.close()
    con = sqlite3.connect(db)
    for t, cols in (("fts_items", "name, content, meta"), ("fts_artifacts", "title, body")):
        con.execute(f"DROP TABLE {t}")
        con.execute(f"CREATE VIRTUAL TABLE {t} USING fts5({cols}, tokenize = 'unicode61 remove_diacritics 2')")
    con.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (7, 'ledger.txt', ?, 'm')", (HINDI,))
    con.execute("INSERT INTO fts_artifacts(rowid, title, body) VALUES (3, 'चैट', 'हिसाब भेजो')")
    con.commit()
    assert needs_migration(con) == ["fts_items", "fts_artifacts"]
    con.close()
    case_mod._SCHEMA_OK.clear()
    c = Case(path)                      # opening upgrades the index
    assert not needs_migration(c.db)
    assert tuple(c.db.execute("SELECT name, content, meta FROM fts_items WHERE rowid=7").fetchone()) == ("ledger.txt", HINDI, "m")
    assert [r[0] for r in c.db.execute("SELECT rowid FROM fts_items WHERE fts_items MATCH 'हिसाब'")] == [7]
    assert [r[0] for r in c.db.execute("SELECT rowid FROM fts_artifacts WHERE fts_artifacts MATCH 'हिसाब'")] == [3]
    assert c.db.execute("SELECT value FROM case_info WHERE key='fts_tokenizer_fts_items'").fetchone()[0].startswith("indic-v1")
    c.close()
    case_mod._SCHEMA_OK.clear()
    c = Case(path)                      # second open: nothing to do
    assert not needs_migration(c.db)
    c.close()
