"""Fuzzy search: edit distance, Indian-name phonetics, Devanagari <-> Latin, query language, API, performance
(analyser/features/fuzzy.py, analyser/api/search.py). Also the deleted / listed-only filters and facets."""
from __future__ import annotations

import json
import random
import time

import pytest
from fastapi.testclient import TestClient

from analyser.api.app import create_app
from analyser.api.search import fuzzy_context, parse_query, run_search
from analyser.core.case import Case
from analyser.features import fuzzy as F

T0 = 1_700_000_000
DOCS = {
    1: ("call_log.txt", "Rajesh Kumar called about the consignment. Mohammed will pay cash."),
    2: ("ledger.txt", "Payment to Rajes Kumar 50000 by bank transfer. Muhammad signed."),
    3: ("note.txt", "rajeshh sent the documents to Laxmi Chaudhary yesterday"),
    4: ("hindi.txt", "राजेश कुमार ने पैसे भेजे। लक्ष्मी को बताओ"),
    5: ("misc.txt", "Lakshmi and Shreenivas met Choudhary and Chowdhury at the harbour warehouse"),
    6: ("srini.txt", "Srinivas and Shrinivas are the same person; Mohammad confirmed the invoice"),
    7: ("other.txt", "an unrelated memo about the quarterly invoice and receipts"),
    8: ("cat.txt", "the cat sat on the mat with a bat"),
}


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    ws = str(tmp_path_factory.mktemp("fz"))
    case = Case.create(ws, "Fuzzy Case", "", "QA")
    db = case.db
    cust = case.custodian_id("Ravi")
    db.execute("INSERT INTO evidence(id, label, source_root, custodian_id, added_at, status) "
               "VALUES (1, 'Disk', '/x', ?, ?, 'done')", (cust, T0))
    for i, (name, text) in DOCS.items():
        meta = json.dumps({"processing": "listed_only"}) if i == 8 else "{}"
        db.execute("INSERT INTO items(id, evidence_id, custodian_id, vpath, name, ext, is_dir, category, size, mtime, "
                   "status, text_len, meta) VALUES (?,?,?,?,?,?,0,'Text',?,?,'ok',?,?)",
                   (i, 1, cust, f"ev1:/{name}", name, "txt", len(text), T0 + i, len(text), meta))
        db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,'')", (i, name, text))
    db.commit()
    stats = F.build_index(db)
    db.commit()
    path, cid = case.path, case.path.rsplit("/", 1)[-1].removesuffix(".case")
    case.close()
    case = Case(path)
    yield {"db": case.db, "ws": ws, "cid": cid, "stats": stats, "path": path}
    case.close()


def S(env, q, **kw):
    return run_search(env["db"], dict({"q": q, "page_size": 50, "facets": False}, **kw))


def ids(res):
    return sorted(it["id"] for it in res["items"])


# ------------------------------------------------------------------ primitives
@pytest.mark.parametrize("group", [("Mohammad", "Mohammed", "Muhammad"), ("Lakshmi", "Laxmi"),
                                   ("Srinivas", "Shrinivas", "Shreenivas"), ("Chaudhary", "Choudhary", "Chowdhury"),
                                   ("Rajesh", "Rajes", "Rajeshh")])
def test_indian_phonetic_key_groups(group):
    keys = {F.indian_key(F.fold(x)) for x in group}
    assert len(keys) == 1, keys


@pytest.mark.parametrize("deva,latin", [("राजेश", "rajesh"), ("कुमार", "kumar"), ("लक्ष्मी", "lakshmi"),
                                        ("सरकार", "sarkar"), ("नमस्ते", "namaste"), ("मोहम्मद", "mohammad")])
def test_devanagari_transliteration(deva, latin):
    assert F.deva_to_latin(deva) == latin
    assert F.indian_key(F.deva_to_latin(deva)) == F.indian_key(latin)


def test_osa_and_metaphone():
    assert F.osa("rajesh", "rajes", 2) == 1
    assert F.osa("ab", "ba", 2) == 1           # transposition counts once
    assert F.osa("kitten", "sitting", 2) == 3  # > maxd -> maxd + 1
    assert F.double_metaphone("Smith") == ("SM0", "XMT")
    assert F.double_metaphone("Knight")[0] == "NT"


def test_index_built(env):
    st = F.status(env["db"])
    assert st["built"] and not st["stale"] and st["terms"] > 40
    assert env["stats"]["devanagari_terms"] >= 4
    terms = {r[0] for r in env["db"].execute("SELECT term FROM fuzzy_terms WHERE script = 'deva'")}
    assert {"राजेश", "कुमार", "लक्ष्मी"} <= terms


# ------------------------------------------------------------------ expansion engine
def test_edit_distance_expansion(env):
    ex = F.get_expander(env["db"])
    alts = {a.term: a for a in ex.expand(env["db"], "rajesh", "edit")}
    assert alts["rajes"].distance == 1 and alts["rajeshh"].distance == 1
    assert {a.term for a in ex.expand(env["db"], "invoce", "edit", 1)} == {"invoice"}
    # ranked by distance then frequency
    ds = [a.distance for a in ex.expand(env["db"], "chaudhary", "edit", 2)]
    assert ds == sorted(ds)


def test_sounds_like_expansion(env):
    ex = F.get_expander(env["db"])
    names = lambda t: {a.term for a in ex.expand(env["db"], t, "sounds")}  # noqa: E731
    assert {"mohammed", "muhammad"} <= names("mohammad")
    assert {"lakshmi", "लक्ष्मी"} <= names("laxmi")
    assert {"shrinivas", "shreenivas"} <= names("srinivas")
    assert {"choudhary", "chowdhury"} <= names("chaudhary")
    assert {"rajesh", "rajes", "rajeshh"} <= names("राजेश")
    assert "राजेश" in names("rajesh") and "कुमार" in names("kumar")
    why = {a.term: a.why for a in ex.expand(env["db"], "rajesh", "sounds")}
    assert why["राजेश"] == "transliteration"


# ------------------------------------------------------------------ query language
def test_query_term_tilde(env):
    r = S(env, "rajesh~")
    assert set(r["expansions"]["rajesh~"]) >= {"rajes", "rajeshh"}
    assert ids(r) == [1, 2, 3]
    assert ids(S(env, "rajesh")) == [1]
    assert any("<mark>" in it["snippet"] for it in r["items"])
    # snippet highlights the matched variant
    snip = next(it["snippet"] for it in r["items"] if it["id"] == 3)
    assert "<mark>rajeshh</mark>" in snip


def test_query_explicit_distance_and_sounds(env):
    e = S(env, "rajes~1")["expansions"]["rajes~1"]
    assert "rajesh" in e and "rajeshh" not in e
    r = S(env, "~~mohammad")
    assert ids(r) == [1, 2, 6]
    r2 = S(env, "sounds:chaudhary")
    assert ids(r2) == [3, 5]
    r3 = S(env, "sounds:rajesh")
    assert 4 in ids(r3)          # Devanagari item found from a Latin query


def test_short_words_not_expanded(env):
    r = S(env, "cat", fuzzy=True)
    assert "cat" not in r.get("expansions", {})
    assert ids(r) == [8]
    r = S(env, "cat~")          # explicit: allowed (distance 1)
    assert {"bat", "mat", "sat"} <= set(r["expansions"]["cat~"])


def test_global_toggle(env):
    r = S(env, "rajesh kumar", fuzzy=True)
    assert "rajesh" in r["expansions"] and "kumar" in r["expansions"]
    assert ids(r) == [1, 2, 4]          # item 3 has rajeshh but no kumar; 4 is Devanagari
    assert ids(S(env, "rajesh kumar")) == [1]


def test_exclude_alts(env):
    r = S(env, "rajesh~", exclude_alts=["rajeshh"])
    assert ids(r) == [1, 2]
    info = {x["term"]: x for x in r["expansion_info"]["rajesh~"]}
    assert info["rajeshh"]["excluded"] and not info["rajes"]["excluded"]
    assert "rajeshh" in r["expansions"]["rajesh~"]     # still listed so it can be re-ticked


def test_phrase_and_near_with_fuzzy(env):
    r = S(env, '"rajesh~ kumar"')
    assert ids(r) == [1, 2]
    assert ids(S(env, '"rajesh kumar"')) == [1]
    r = S(env, "NEAR(rajesh~ kumar, 2)")
    assert ids(r) == [1, 2]


def test_field_scope_with_fuzzy(env):
    assert ids(S(env, "name:ledgr~")) == [2]
    assert ids(S(env, "content:ledgr~")) == []
    assert ids(S(env, "content:(rajesh~ consignment)")) == [1]


def test_negation_and_group(env):
    assert ids(S(env, "kumar -rajes~")) == []
    assert ids(S(env, "~~kumar -rajes~")) == [4]
    assert ids(S(env, "~~kumar -~~rajes")) == []
    assert ids(S(env, "(rajesh~ OR laxmi) yesterday")) == [3]


@pytest.mark.parametrize("q", ["~", "~~", "a~~", "~1", "rajesh~9", "\"~\"", "sounds:", "sounds:~", "NEAR(~ ~~, 3)",
                               "name:~", "(~~)", "-~", "x~ OR", "*~", "~*", "\"rajesh~ ", "राजेश~"])
def test_query_error_safety(env, q):
    r = S(env, q)
    assert isinstance(r["total"], int)
    r = S(env, q, fuzzy=True)
    assert isinstance(r["total"], int)


def test_without_index_and_without_connection(env, tmp_path):
    # no connection (other callers of parse_query): markers stripped, literal search
    assert parse_query("rajesh~").match == '"rajesh"'
    assert parse_query("~~rajesh").match == '"rajesh"'
    case = Case.create(str(tmp_path), "Empty")
    try:
        case.db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1, 'E', '/x', 0, 'done')")
        case.db.execute("INSERT INTO items(id, evidence_id, vpath, name, is_dir, category) "
                        "VALUES (1, 1, 'v', 'a.txt', 0, 'Text')")
        case.db.execute("INSERT INTO fts_items(rowid, name, content, meta) VALUES (1, 'a.txt', 'rajesh', '')")
        case.db.commit()
        r = run_search(case.db, {"q": "rajesh~"})
        assert r["total"] == 1 and r["fuzzy_index"]["built"] is False
    finally:
        case.close()


def test_implicit_and_with_groups():
    assert parse_query("a (b OR c)").match == '"a" AND ( "b" OR "c" )'
    assert parse_query('"a" "b"').match == '"a" "b"'


# ------------------------------------------------------------------ API
def test_api_index_job_status_expand(env):
    with TestClient(create_app(env["ws"])) as client:
        c = env["cid"]
        st = client.get(f"/api/cases/{c}/fuzzy/status").json()
        assert st["built"] is True
        jid = client.post(f"/api/cases/{c}/fuzzy/index", headers={"X-Examiner": "QA"}).json()["job_id"]
        for _ in range(100):
            j = client.get(f"/api/cases/{c}/fuzzy/status").json()
            if j.get("job", {}).get("status") in ("done", "failed"):
                break
            time.sleep(0.05)
        assert j["job"] == {"id": jid, "status": "done"}
        e = client.get(f"/api/cases/{c}/fuzzy/expand", params={"term": "Laxmi", "mode": "sounds"}).json()
        assert "lakshmi" in [a["term"] for a in e["alternatives"]] and e["keys"]["phonetic"] == "laksma"
        r = client.post(f"/api/cases/{c}/search", json={"q": "rajesh~"}).json()
        assert r["total"] == 3 and r["expansions"]
        assert client.get(f"/api/cases/{c}/fuzzy/expand", params={"term": "x", "mode": "bad"}).status_code == 400
        audit = [r[0] for r in env["db"].execute("SELECT action FROM audit WHERE action = 'fuzzy.index'")]
        assert audit


# ------------------------------------------------------------------ deleted / listed-only
def test_deleted_and_listed_filters(env, tmp_path):
    db = env["db"]
    # without fs_meta table: deleted filter matches nothing, no facet
    has = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'fs_meta'").fetchone()
    if not has:
        assert S(env, "", filters={"deleted": True})["total"] == 0
        db.execute("CREATE TABLE fs_meta (item_id INTEGER PRIMARY KEY, deleted INTEGER DEFAULT 0)")
    db.execute("INSERT OR REPLACE INTO fs_meta(item_id, deleted) VALUES (3, 1), (4, 0)")
    db.commit()
    assert ids(S(env, "", filters={"deleted": True})) == [3]
    assert 3 not in ids(S(env, "", filters={"deleted": False}))
    assert ids(S(env, "is:deleted")) == [3]
    assert 3 not in ids(S(env, "-is:deleted"))
    assert ids(S(env, "", filters={"listed_only": True})) == [8]
    assert ids(S(env, "is:listed")) == [8]
    assert 8 not in ids(S(env, "", filters={"listed_only": False}))
    fac = run_search(db, {"q": "", "page_size": 1})["facets"]
    assert fac["deleted"] == [{"value": "deleted", "label": "Deleted", "count": 1}]
    proc = {f["value"]: f["count"] for f in fac["processing"]}
    assert proc == {"listed_only": 1, "processed": len(DOCS) - 1}
    fac2 = run_search(db, {"q": "invoice", "page_size": 1})["facets"]
    assert "deleted" not in fac2 and "processing" not in fac2


# ------------------------------------------------------------------ performance
def _word(r, letters="aaeeiioourrsttnnlldkmhpbcgjvy"):
    return "".join(r.choice(letters) for _ in range(r.randint(4, 10)))


def test_performance_index_build_and_expansion(tmp_path):
    """100k items -> index build < 30 s; expansion < 50 ms."""
    r = random.Random(7)
    vocab = [_word(r) for _ in range(150_000)] + ["rajesh", "rajes", "mohammed", "kumar"]
    case = Case.create(str(tmp_path), "Perf")
    db = case.db
    try:
        rows = []
        for i in range(1, 100_001):
            rows.append((i, f"f{i}.txt", " ".join(r.choice(vocab) for _ in range(40))))
        db.execute("INSERT INTO evidence(id, label, source_root, added_at, status) VALUES (1, 'E', '/x', 0, 'done')")
        db.executemany("INSERT INTO items(id, evidence_id, vpath, name, is_dir, category) VALUES (?, 1, 'v' || ?, ?, 0, 'Text')",
                       [(i, i, n) for i, n, _ in rows])
        db.executemany("INSERT INTO fts_items(rowid, name, content, meta) VALUES (?,?,?,'')", rows)
        db.commit()
        t = time.monotonic()
        st = F.build_index(db)
        db.commit()
        build = time.monotonic() - t
        assert st["terms"] > 100_000
        assert build < 30, build
        ex = F.get_expander(db)
        worst = 0.0
        for w, mode in [("rajesh", "both"), ("mohamed", "both"), ("kumaar", "sounds"), ("transfered", "edit"),
                        ("abcdefghij", "edit")]:
            t = time.perf_counter()
            ex.expand(db, w, mode)
            worst = max(worst, time.perf_counter() - t)
        assert worst < 0.05, worst
        t = time.perf_counter()
        fz = fuzzy_context(db, {"fuzzy": True})
        parse_query("rajesh kumar mohamed transfered", fz)
        assert time.perf_counter() - t < 0.2
    finally:
        case.close()
