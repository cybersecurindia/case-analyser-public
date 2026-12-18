"""Fuzzy search (Intella-style): misspellings, Indian-name spelling variants and Devanagari <-> Latin script.

The query language (analyser/api/search.py) expands
  term~  term~1  term~2      edit distance (Damerau/OSA; auto = 1 for words of <= 5 letters, else 2)
  ~~term  sounds:term        sounds-like: Indian-name phonetic key, Double Metaphone, Devanagari transliteration
into OR groups of real terms of THIS case, taken from a case vocabulary built here:

  * vocabulary  - every alphabetic term of the full-text index (fts5vocab 'row' over fts_items, with document
                  frequency) plus Devanagari words harvested from the stored text (the FTS tokenizer splits
                  Devanagari words at vowel signs, so they are not whole terms in fts5vocab);
  * edit index  - symmetric-delete (SymSpell-style) neighbourhood: each term and its single-character deletions,
                  hashed (CRC-32) and packed with the term id into one sorted array (BLOB, loaded once per process);
                  queries generate their own neighbourhood, candidates are verified with a bounded OSA distance;
  * phonetic    - `pkey`: rule-based normaliser for Indian names written in Latin script (aa/a, ee/i, oo/u, sh/s,
                  ph/f, v/w, z/j, th/t, dh/d, kh/k, doubled letters, trailing h, vowel runs) and Double Metaphone;
  * Devanagari  - ITRANS / ISO-15919-like transliteration to a Latin skeleton (with schwa deletion), keyed with
                  the same `pkey`, so राजेश <-> rajesh / rajes / rajeshh.

Everything here is DERIVED and only steers which terms are searched; every alternative is shown to the
examiner (`expansions` in the search response) and can be switched off (`exclude_alts`).

  GET  /cases/{c}/fuzzy/status                 index state (built, terms, built_at, stale)
  POST /cases/{c}/fuzzy/index                  (re)build the vocabulary index as a job (audited)
  GET  /cases/{c}/fuzzy/expand?term=&mode=     explain the expansion of one term (mode edit|sounds|both)
"""
from __future__ import annotations

import bisect
import json
import re
import sqlite3
import threading
import time
import unicodedata
import zlib
from array import array
from dataclasses import dataclass

from fastapi import APIRouter, HTTPException, Request

from analyser.api import jobs as case_jobs
from analyser.api.state import actor_of, state_of
from analyser.core.case import Case

from ._dmetaphone import double_metaphone

router = APIRouter()

VERSION = 1
MAX_ALTS = 50              # alternatives per term (ranked by distance, then document frequency)
MIN_AUTO_LEN = 4           # words of <= 3 letters are never expanded by the global toggle / sounds-like
MAX_TERM_LEN = 32
_DEVA = re.compile(r"[\u0900-\u097F]")
_DEVA_WORD = re.compile(r"[\u0900-\u0963\u0966-\u097F]+")
_LATIN_WORD = re.compile(r"^[a-z]+$")


# ------------------------------------------------------------------ normalisation
def fold(term: str) -> str:
    """Query term -> index form: lower case; Latin diacritics removed (as the unicode61 tokenizer does)."""
    t = unicodedata.normalize("NFC", (term or "").strip().lower())
    if _DEVA.search(t):
        return t
    return "".join(ch for ch in unicodedata.normalize("NFKD", t) if not unicodedata.combining(ch))


def script_of(term: str) -> str:
    if _DEVA.search(term):
        return "deva"
    if _LATIN_WORD.match(term):
        return "latin"
    return "other"


_PK_STEPS = [
    (re.compile(r"[^a-z]"), ""),
    (re.compile(r"x"), "ks"),
    (re.compile(r"ch+"), "C"),          # ch / chh  (kept apart from hard c)
    (re.compile(r"c(?=[eiy])"), "s"),
    (re.compile(r"ck|c|q"), "k"),
    (re.compile(r"ph"), "f"),
    (re.compile(r"sh|zh"), "s"),
    (re.compile(r"([tdkgbjp])h"), r"\1"),   # th dh kh gh bh jh -> t d k g b j
    (re.compile(r"z"), "j"),
    (re.compile(r"o[uw](?=[^aeiouy]|$)"), "au"),   # ow / ou before a consonant (Chowdhury / Choudhary)
    (re.compile(r"w"), "v"),
    (re.compile(r"([^aeiou])y(?=[^aeiou]|$)"), r"\1i"),   # consonant-y as a vowel (Vijay / Vijai)
    (re.compile(r"(.)\1+"), r"\1"),     # doubled letters
    (re.compile(r"(?<=.)h$"), ""),      # trailing h
    (re.compile(r"[aeiou]+"), "a"),     # vowel runs -> one vowel class
]


def indian_key(word: str) -> str:
    """Phonetic key for (Indian) names written in Latin script: Mohammad/Mohammed/Muhammad -> mahamad,
    Lakshmi/Laxmi -> laksma, Srinivas/Shrinivas/Shreenivas -> sranavas, Chaudhary/Choudhary/Chowdhury -> Cadara."""
    s = (word or "").lower()
    for rx, rep in _PK_STEPS:
        s = rx.sub(rep, s)
    return s


# ------------------------------------------------------------------ Devanagari -> Latin
_D_VOW = {"अ": "a", "आ": "a", "इ": "i", "ई": "i", "उ": "u", "ऊ": "u", "ऋ": "ri", "ॠ": "ri", "ऌ": "li", "ए": "e",
          "ऐ": "ai", "ओ": "o", "औ": "au", "ऍ": "e", "ऑ": "o", "ऎ": "e", "ऒ": "o"}
_D_MATRA = {"ा": "a", "ि": "i", "ी": "i", "ु": "u", "ू": "u", "ृ": "ri", "ॄ": "ri", "े": "e", "ै": "ai", "ो": "o",
            "ौ": "au", "ॅ": "e", "ॉ": "o", "ॆ": "e", "ॊ": "o", "ॢ": "li"}
_D_CONS = {"क": "k", "ख": "kh", "ग": "g", "घ": "gh", "ङ": "n", "च": "ch", "छ": "chh", "ज": "j", "झ": "jh", "ञ": "n",
           "ट": "t", "ठ": "th", "ड": "d", "ढ": "dh", "ण": "n", "त": "t", "थ": "th", "द": "d", "ध": "dh", "न": "n",
           "प": "p", "फ": "ph", "ब": "b", "भ": "bh", "म": "m", "य": "y", "र": "r", "ल": "l", "ळ": "l", "व": "v",
           "श": "sh", "ष": "sh", "स": "s", "ह": "h", "ऩ": "n", "ऱ": "r", "ऴ": "l",
           "क़": "q", "ख़": "kh", "ग़": "g", "ज़": "z", "ड़": "r", "ढ़": "rh", "फ़": "f", "य़": "y"}
_D_NUKTA = {"क": "q", "ख": "kh", "ग": "g", "ज": "z", "ड": "r", "ढ": "rh", "फ": "f", "य": "y"}
_VIRAMA, _NUKTA = "्", "़"


def deva_to_latin(word: str) -> str:
    """Rule-based (ITRANS / ISO-15919-like) transliteration of a Devanagari word to a plain Latin skeleton:
    राजेश -> rajesh, कुमार -> kumar, लक्ष्मी -> lakshmi, सरकार -> sarkar (word-final and V C a C V schwa deletion)."""
    w = unicodedata.normalize("NFC", word or "")
    # syllables: [consonant cluster (list), vowel or None(=inherent a) or '' (virama, no vowel), extra (anusvara...)]
    syl: list[list] = []
    i, n = 0, len(w)
    while i < n:
        ch = w[i]
        if ch in _D_CONS or (ch + (w[i + 1] if i + 1 < n else "")) in _D_CONS:
            cons = []
            while i < n and w[i] in _D_CONS:
                c = _D_CONS[w[i]]
                if i + 1 < n and w[i + 1] == _NUKTA:
                    c = _D_NUKTA.get(w[i], c)
                    i += 1
                cons.append(c)
                i += 1
                if i < n and w[i] == _VIRAMA:
                    i += 1
                    if i < n and w[i] in _D_CONS:
                        continue          # conjunct
                    syl.append([cons, "", ""])
                    cons = None
                    break
                break
            if cons is None:
                continue
            vow = None
            if i < n and w[i] in _D_MATRA:
                vow = _D_MATRA[w[i]]
                i += 1
            syl.append([cons, vow, ""])
        elif ch in _D_VOW:
            syl.append([[], _D_VOW[ch], ""])
            i += 1
        elif ch in "ंँ":
            if syl:
                syl[-1][2] += "n"
            i += 1
        elif ch == "ः":
            if syl:
                syl[-1][2] += "h"
            i += 1
        elif "०" <= ch <= "९":
            syl.append([[], str(ord(ch) - ord("०")), ""])
            i += 1
        elif ch == "ॐ":
            syl.append([[], "om", ""])
            i += 1
        else:
            i += 1
    # schwa deletion: final inherent a (multi-syllable words); medial  V C(a) C V  -> drop
    if len(syl) > 1 and syl[-1][1] is None and syl[-1][0] and not syl[-1][2]:
        syl[-1][1] = ""
    for k in range(1, len(syl) - 1):
        cur, prev, nxt = syl[k], syl[k - 1], syl[k + 1]
        if (cur[1] is None and len(cur[0]) == 1 and not cur[2] and prev[1] != "" and len(nxt[0]) == 1
                and nxt[1] != "" and (k + 1 < len(syl) - 1 or nxt[1] is not None)):
            cur[1] = ""
    out = []
    for cons, vow, extra in syl:
        out.append("".join(cons) + ("a" if vow is None else vow) + extra)
    return "".join(out)


def phonetic_keys(term: str) -> tuple[str | None, str | None, str | None, str | None]:
    """term -> (pkey, dm1, dm2, translit)."""
    sc = script_of(term)
    if sc == "deva":
        lat = deva_to_latin(term)
        return (indian_key(lat) or None), None, None, lat or None
    if sc == "latin" and len(term) >= 2:
        p, s = double_metaphone(term)
        return indian_key(term) or None, p or None, s or None, None
    return None, None, None, None


# ------------------------------------------------------------------ edit distance
def osa(a: str, b: str, maxd: int) -> int:
    """Optimal-string-alignment (Damerau) distance, early exit: returns maxd + 1 when larger than maxd."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > maxd:
        return maxd + 1
    prev2 = None
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        ai = a[i - 1]
        best = i
        for j in range(1, lb + 1):
            cost = 0 if ai == b[j - 1] else 1
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if prev2 is not None and i > 1 and j > 1 and ai == b[j - 2] and a[i - 2] == b[j - 1]:
                v = min(v, prev2[j - 2] + 1)
            cur[j] = v
            if v < best:
                best = v
        if best > maxd:
            return maxd + 1
        prev2, prev = prev, cur
    return prev[lb] if prev[lb] <= maxd else maxd + 1


_crc = zlib.crc32


def _sorted_blob(packed: list[int]) -> bytes:
    """Sorted uint64 array as bytes (numpy when installed - optional - else list.sort)."""
    try:
        import numpy as np
        return np.sort(np.fromiter(packed, dtype=np.uint64, count=len(packed))).tobytes()
    except ImportError:
        packed.sort()
        return array("Q", packed).tobytes()


def _h(s: str) -> int:
    return zlib.crc32(s.encode("utf-8"))


def _del1(t: str) -> set[str]:
    return {t[:i] + t[i + 1:] for i in range(len(t))}


def auto_distance(term: str) -> int:
    return 1 if len(term) <= 5 else 2


# ------------------------------------------------------------------ build
def _vocab(con) -> list[tuple[str, int]]:
    con.execute("DROP TABLE IF EXISTS temp.fuzzy_vocab")
    con.execute("CREATE VIRTUAL TABLE temp.fuzzy_vocab USING fts5vocab(main, fts_items, 'row')")
    try:
        out = []
        for term, doc in con.execute("SELECT term, doc FROM temp.fuzzy_vocab"):
            if 2 <= len(term) <= MAX_TERM_LEN and term.isalpha() and not _DEVA.search(term):
                out.append((term, doc))
        return out
    finally:
        con.execute("DROP TABLE IF EXISTS temp.fuzzy_vocab")


def _deva_vocab(con, cancelled=None) -> dict[str, int]:
    """Whole Devanagari words from the stored text of items that contain Devanagari at all."""
    con.execute("DROP TABLE IF EXISTS temp.fuzzy_vocab")
    con.execute("CREATE VIRTUAL TABLE temp.fuzzy_vocab USING fts5vocab(main, fts_items, 'row')")
    try:
        toks = [t for (t,) in con.execute("SELECT term FROM temp.fuzzy_vocab WHERE term >= 'ऀ' AND term < 'ॿ'")]
    finally:
        con.execute("DROP TABLE IF EXISTS temp.fuzzy_vocab")
    if not toks:
        return {}
    df: dict[str, int] = {}
    ids: set[int] = set()
    for k in range(0, len(toks), 200):
        expr = " OR ".join('"' + t.replace('"', '""') + '"' for t in toks[k:k + 200])
        ids.update(r[0] for r in con.execute("SELECT rowid FROM fts_items WHERE fts_items MATCH ?", (expr,)))
    for n, rid in enumerate(sorted(ids)):
        if cancelled and n % 500 == 0 and cancelled():
            raise case_jobs.Cancelled()
        r = con.execute("SELECT name, content, meta FROM fts_items WHERE rowid = ?", (rid,)).fetchone()
        words = set()
        for col in r or ():
            if col:
                words.update(m.group(0) for m in _DEVA_WORD.finditer(col))
        for wd in words:
            wd = unicodedata.normalize("NFC", wd)
            if 2 <= len(wd) <= MAX_TERM_LEN and any(c in _D_CONS or c in _D_VOW for c in wd):
                df[wd] = df.get(wd, 0) + 1
    return df


def build_index(con: sqlite3.Connection, progress=None, cancelled=None) -> dict:
    """(Re)build the case vocabulary, phonetic keys and edit index. Idempotent; runs in the caller's transaction."""
    t0 = time.monotonic()
    vocab = _vocab(con)
    deva = _deva_vocab(con, cancelled)
    terms = [(t, d, script_of(t)) for t, d in vocab] + [(t, d, "deva") for t, d in deva.items()]
    total = len(terms)
    con.execute("DELETE FROM fuzzy_terms")
    con.execute("DELETE FROM fuzzy_meta")
    packed: list[int] = []
    alpha: dict[str, dict[str, int]] = {}
    rows = []
    for tid, (t, d, sc) in enumerate(terms, 1):
        pk, d1, d2, tr = phonetic_keys(t)
        rows.append((tid, t, d, sc, pk, d1, d2, tr))
        hs = {_crc(x.encode("utf-8")) for x in _del1(t)} if len(t) > 1 else set()
        hs.add(_crc(t.encode("utf-8")))
        packed.extend((h << 32) | tid for h in hs)
        al = alpha.setdefault(sc, {})
        for ch in set(t):
            al[ch] = al.get(ch, 0) + d
        if len(rows) >= 20000:
            con.executemany("INSERT INTO fuzzy_terms(id, term, df, script, pkey, dm1, dm2, translit) "
                            "VALUES (?,?,?,?,?,?,?,?)", rows)
            rows = []
            if progress:
                progress(tid, total)
            if cancelled and cancelled():
                raise case_jobs.Cancelled()
    if rows:
        con.executemany("INSERT INTO fuzzy_terms(id, term, df, script, pkey, dm1, dm2, translit) "
                        "VALUES (?,?,?,?,?,?,?,?)", rows)
    blob = _sorted_blob(packed)
    n_keys = len(packed)
    del packed
    n_items = con.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    alphabets = {sc: "".join(sorted(al, key=lambda c: -al[c])[:80]) for sc, al in alpha.items()}
    meta = {"version": VERSION, "built_at": time.time(), "terms": total, "deva_terms": len(deva), "items": n_items,
            "keys": n_keys, "alphabets": alphabets}
    con.execute("INSERT INTO fuzzy_meta(key, value) VALUES ('meta', ?)", (json.dumps(meta),))
    con.execute("INSERT INTO fuzzy_meta(key, value) VALUES ('del_index', ?)", (blob,))
    if progress:
        progress(total, total)
    return {"terms": total, "devanagari_terms": len(deva), "edit_keys": n_keys,
            "seconds": round(time.monotonic() - t0, 2)}


def read_meta(con) -> dict | None:
    try:
        r = con.execute("SELECT value FROM fuzzy_meta WHERE key = 'meta'").fetchone()
    except sqlite3.Error:
        return None
    return json.loads(r[0]) if r else None


def status(con) -> dict:
    m = read_meta(con)
    if not m:
        return {"built": False, "derived": True}
    n_items = con.execute("SELECT COUNT(*) FROM items").fetchone()[0]
    return {"built": True, "derived": True, "terms": m["terms"], "devanagari_terms": m.get("deva_terms", 0),
            "built_at": m["built_at"], "stale": n_items != m.get("items"), "version": m.get("version")}


# ------------------------------------------------------------------ expansion
@dataclass
class Alt:
    term: str
    why: str           # 'edit' | 'phonetic' | 'metaphone' | 'transliteration'
    distance: int
    df: int

    def as_dict(self) -> dict:
        return {"term": self.term, "why": self.why, "distance": self.distance, "df": self.df}


class Expander:
    """Per-case expansion engine. Loaded once per process per index build; thread-safe (read only)."""

    def __init__(self, meta: dict, keys: array):
        self.meta = meta
        self.keys = keys
        self.alphabets = meta.get("alphabets") or {}

    # -- candidates for edit distance <= k (symmetric delete; stored side has <= 1 deletion)
    def _neighbourhood(self, q: str, k: int) -> set[str]:
        keys = {q} | _del1(q)
        if k >= 2:
            d1 = _del1(q)
            for x in d1:
                keys |= _del1(x)
            alpha = self.alphabets.get(script_of(q)) or self.alphabets.get("latin") or ""
            variants = set()
            for i in range(len(q) + 1):
                for c in alpha:
                    variants.add(q[:i] + c + q[i:])                 # insertion
                    if i < len(q) and c != q[i]:
                        variants.add(q[:i] + c + q[i + 1:])         # substitution
                if i < len(q) - 1:
                    variants.add(q[:i] + q[i + 1] + q[i] + q[i + 2:])   # transposition
            for v in variants:
                keys.add(v)
                keys |= _del1(v)
        return keys

    def _ids_for(self, keys) -> set[int]:
        arr = self.keys
        out: set[int] = set()
        lo_b = bisect.bisect_left
        for k in keys:
            h = _h(k) << 32
            lo = lo_b(arr, h)
            hi = lo
            n = len(arr)
            while hi < n and arr[hi] >> 32 == h >> 32:
                out.add(arr[hi] & 0xFFFFFFFF)
                hi += 1
        return out

    def edit_alts(self, con, q: str, k: int) -> list[Alt]:
        if not q or len(q) > MAX_TERM_LEN:
            return []
        ids = self._ids_for(self._neighbourhood(q, k))
        ids.discard(0)
        out = []
        idl = list(ids)
        for s in range(0, len(idl), 900):
            chunk = idl[s:s + 900]
            for term, df in con.execute(f"SELECT term, df FROM fuzzy_terms WHERE id IN ({','.join('?' * len(chunk))})",
                                        chunk):
                if term == q:
                    continue
                d = osa(q, term, k)
                if d <= k:
                    out.append(Alt(term, "edit", d, df))
        return out

    def sound_alts(self, con, q: str) -> list[Alt]:
        sc = script_of(q)
        if sc == "deva":
            lat = deva_to_latin(q)
            pk, dms = indian_key(lat), [c for c in double_metaphone(lat) if c]
            qlat = lat
        elif sc == "latin":
            pk, dms = indian_key(q), [c for c in double_metaphone(q) if c]
            qlat = q
        else:
            return []
        if not pk:
            return []
        rows = {}
        for r in con.execute("SELECT term, df, script, pkey, translit FROM fuzzy_terms WHERE pkey = ? "
                             "ORDER BY df DESC LIMIT 2000", (pk,)):
            rows[r[0]] = (r, "pkey")
        if dms:
            qm = ",".join("?" * len(dms))
            for r in con.execute(f"SELECT term, df, script, pkey, translit FROM fuzzy_terms WHERE dm1 IN ({qm}) "
                                 f"UNION SELECT term, df, script, pkey, translit FROM fuzzy_terms WHERE dm2 IN ({qm}) "
                                 f"ORDER BY 2 DESC LIMIT 2000", dms + dms):
                rows.setdefault(r[0], (r, "dm"))
        out = []
        lq = len(qlat)
        for term, ((t, df, tsc, tpk, tr), how) in rows.items():
            if term == q:
                continue
            other = tr if tsc == "deva" else t
            if not other:
                continue
            if how == "pkey":
                bound = max(3, (lq + 1) // 2)
                d = osa(qlat, other, bound)
                if d > bound:
                    continue
                why = "transliteration" if (tsc == "deva") != (sc == "deva") else "phonetic"
            else:
                bound = max(1, lq // 4)
                d = osa(qlat, other, bound)
                if d > bound or tsc == "deva":
                    continue
                why = "metaphone"
            out.append(Alt(term, why, max(d, 1), df))
        return out

    def expand(self, con, term: str, mode: str, distance: int | None = None, limit: int = MAX_ALTS) -> list[Alt]:
        """mode: 'edit' (distance None = auto), 'sounds', 'both'. Returns ranked alternatives (term excluded)."""
        q = fold(term)
        if not q:
            return []
        alts: dict[str, Alt] = {}
        if mode in ("edit", "both"):
            k = auto_distance(q) if distance is None else max(0, min(2, distance))
            if len(q) <= 3:
                k = min(k, 1)
            if k:
                for a in self.edit_alts(con, q, k):
                    alts[a.term] = a
        if mode in ("sounds", "both"):
            for a in self.sound_alts(con, q):
                cur = alts.get(a.term)
                if cur is None or (cur.why == "edit" and a.why == "transliteration"):
                    alts[a.term] = a
        order = {"edit": 0, "phonetic": 0, "transliteration": 0, "metaphone": 1}
        ranked = sorted(alts.values(), key=lambda a: (a.distance, order[a.why], -a.df, a.term))
        return ranked[:limit]


_CACHE: dict[tuple, Expander] = {}
_CACHE_LOCK = threading.Lock()


def get_expander(con) -> Expander | None:
    meta = read_meta(con)
    if not meta:
        return None
    try:
        db_file = con.execute("PRAGMA database_list").fetchone()[2] or f"mem:{id(con)}"
    except sqlite3.Error:
        db_file = f"mem:{id(con)}"
    key = (db_file, meta.get("built_at"))
    with _CACHE_LOCK:
        ex = _CACHE.get(key)
    if ex is not None:
        return ex
    r = con.execute("SELECT value FROM fuzzy_meta WHERE key = 'del_index'").fetchone()
    keys = array("Q")
    if r and r[0]:
        keys.frombytes(r[0])
    ex = Expander(meta, keys)
    with _CACHE_LOCK:
        for k in [k for k in _CACHE if k[0] == db_file]:
            del _CACHE[k]
        _CACHE[key] = ex
    return ex


# ------------------------------------------------------------------ hooks / jobs / API
def on_ingest_finalise(case, actor):
    res = build_index(case.db)
    case.audit("fuzzy.index", actor, None, dict(res, trigger="ingest"))
    return res


def run_job(case_path: str, job_id: int, actor: str | None):
    case = Case(case_path)
    try:
        case_jobs._start(case, job_id, "fuzzy_index")
        res = build_index(case.db, progress=lambda d, t: case.job_update(job_id, done=d, total=t, commit=False),
                          cancelled=lambda: case_jobs._cancelled(case, job_id))
        case.audit("fuzzy.index", actor, None, dict(res, trigger="manual"))
        case.db.commit()
        case.job_update(job_id, status="done", phase="done", result=res, finished_at=time.time(),
                        message=f"Fuzzy-search vocabulary: {res['terms']} term(s) indexed in {res['seconds']} s")
    except BaseException as exc:  # noqa: BLE001
        try:
            case.db.rollback()
        except Exception:  # noqa: BLE001
            pass
        case_jobs._fail(case_path, job_id, exc)
    finally:
        case.close()


@router.get("/cases/{c}/fuzzy/status")
def fuzzy_status(c: str, request: Request):
    with state_of(request).ro(c) as case:
        st = status(case.db)
        r = case.db.execute("SELECT id, status FROM jobs WHERE kind = 'fuzzy_index' ORDER BY id DESC LIMIT 1"
                            ).fetchone()
        if r:
            st["job"] = {"id": r[0], "status": r[1]}
        return st


@router.post("/cases/{c}/fuzzy/index")
def fuzzy_index(c: str, request: Request):
    st = state_of(request)
    with st.rw(c) as case:
        busy = case.db.execute("SELECT id, kind FROM jobs WHERE status IN ('queued', 'running') AND "
                               "kind IN ('ingest', 'fuzzy_index') ORDER BY id LIMIT 1").fetchone()
        if busy:
            if busy[1] == "fuzzy_index":
                return {"job_id": busy[0]}
            raise HTTPException(409, f"A {busy[1]} job (#{busy[0]}) is still active on this case; "
                                     f"the fuzzy index is rebuilt automatically when it finishes")
        job_id = case.job_create("fuzzy_index", {"actor": actor_of(request)})
        path = case.path
    st.start_job_thread(path, job_id, run_job, path, job_id, actor_of(request))
    return {"job_id": job_id}


@router.get("/cases/{c}/fuzzy/expand")
def fuzzy_expand(c: str, request: Request, term: str, mode: str = "both", distance: int | None = None):
    if mode not in ("edit", "sounds", "both"):
        raise HTTPException(400, "mode must be edit, sounds or both")
    with state_of(request).ro(c) as case:
        ex = get_expander(case.db)
        if ex is None:
            return {"term": term, "built": False, "alternatives": []}
        t0 = time.perf_counter()
        alts = ex.expand(case.db, term, mode, distance)
        q = fold(term)
        pk, d1, d2, tr = phonetic_keys(q)
        return {"term": term, "built": True, "folded": q, "keys": {"phonetic": pk, "metaphone": [x for x in (d1, d2) if x],
                                                                    "transliteration": tr},
                "alternatives": [a.as_dict() for a in alts], "took_ms": round((time.perf_counter() - t0) * 1000, 1)}
