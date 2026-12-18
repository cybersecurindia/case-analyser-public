"""Search engine: user query language -> FTS5 MATCH + SQL filters, ranking, snippets, facets.

Query language (docs/API.md):
  words (implicit AND), AND / OR / NOT, parentheses, "phrases", prefix*, NEAR(a b, 5),
  column scopes name: content: meta: (aliases filename:, body:, text:), -term (exclude),
  shortcuts turned into SQL filters: ext: cat:/category: from: to: participant: custodian: tag: status:
  size>10mb size<1k after: before: dup:no|yes lang: in:archive has:text has:attachment
  has:ocr (OCR'd) is:scanned is:needs_ocr (scanned, no OCR engine)
  hash:known_bad|known_good|alert|custom|any|none (hash-set hits, docs/FEATURES_B1.md §3).
  is:deleted (file-system deleted, recovered from an image) is:listed (listed only, content not processed).
  Fuzzy (analyser/features/fuzzy.py): term~ term~1 term~2 (edit distance), ~~term / sounds:term (phonetic +
  Devanagari transliteration); inside "phrases" and NEAR() per word; request `fuzzy: true` expands every plain
  word of >= 4 letters; `exclude_alts` drops alternatives. Expansions are reported in the response.
  A shortcut preceded by '-' or NOT excludes instead of filters (-ext:pdf, NOT hash:known_good).
Every user token is quoted before reaching FTS5, so punctuation (emails, hyphens, dots,
URLs) can never produce a syntax error; FTS operators are only recognised in upper case.
"""
from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field

from fastapi import HTTPException

from analyser.core.categories import CATEGORIES, GROUP_OF, GROUPS

from .items import hash_cat_order, summaries
from .util import int_list, parse_size, parse_time, qmarks, str_list, time_param

BM25 = "bm25(fts_items, 10.0, 1.0, 2.0)"
COLUMN_SCOPES = {"name": "name", "filename": "name", "file": "name", "content": "content", "body": "content",
                 "text": "content", "meta": "meta", "metadata": "meta"}
SHORTCUTS = {"ext", "cat", "category", "from", "to", "participant", "custodian", "tag", "status", "dup", "after", "before",
             "lang", "in", "has", "is", "hash"}
HASH_CATEGORIES = ("known_bad", "known_good", "alert", "custom")
HASH_CATEGORY_LABEL = {"known_bad": "Known bad", "known_good": "Known good", "alert": "Alert", "custom": "Custom"}
_HASH_ALIASES = {"known_bad": "known_bad", "knownbad": "known_bad", "bad": "known_bad",
                 "known_good": "known_good", "knowngood": "known_good", "good": "known_good", "nsrl": "known_good",
                 "alert": "alert", "alerts": "alert", "custom": "custom"}
_SIZE_RE = re.compile(r"^size(>=|<=|>|<|=|:)(\d+(?:\.\d+)?)(b|kb?|mb?|gb?|tb?)?$", re.I)
_HAS_WORD = re.compile(r"\w", re.U)
SNIP_START, SNIP_END = "\x02", "\x03"
MAX_PAGE_SIZE = 1000
SIZE_BANDS = [  # (value, label, min, max)
    ("0-10240", "< 10 KB", 0, 10240),
    ("10240-1048576", "10 KB – 1 MB", 10240, 1048576),
    ("1048576-10485760", "1 – 10 MB", 1048576, 10485760),
    ("10485760-104857600", "10 – 100 MB", 10485760, 104857600),
    ("104857600-1073741824", "100 MB – 1 GB", 104857600, 1073741824),
    ("1073741824-", "> 1 GB", 1073741824, None),
]
SORT_FIELDS = {"name": "name COLLATE NOCASE", "size": "size", "mtime": "mtime", "doc_time": "doc_time",
               "category": "category", "ext": "ext", "hits": "hits", "score": "score",
               # e-mail sorts: sender address then display name / first To recipient (non-e-mail items last)
               "from": "(SELECT from_addr FROM emails em WHERE em.item_id = temp._m.id)",
               "to": "(SELECT json_extract(em.to_addrs, '$[0]') FROM emails em WHERE em.item_id = temp._m.id)"}
SORT_TIEBREAK = {"from": "(SELECT from_name FROM emails em WHERE em.item_id = temp._m.id) COLLATE NOCASE"}
RECIPIENT_FIELDS = {"to": "to_addrs", "cc": "cc_addrs", "bcc": "bcc_addrs"}
ADDRESS_FACET_LIMIT = 50


class QueryError(Exception):
    pass


@dataclass
class ParsedQuery:
    fts: str = ""                       # positive FTS5 expression ('' = none)
    negative: str = ""                  # FTS5 expression of excluded terms ('' = none)
    terms: list = field(default_factory=list)   # [(text, is_prefix)] for highlighting
    shortcuts: dict = field(default_factory=dict)  # key -> list of values
    size_ops: list = field(default_factory=list)   # [(op, bytes)]
    neg_shortcuts: dict = field(default_factory=dict)  # excluded shortcuts (-ext:pdf / NOT hash:known_good)
    neg_size_ops: list = field(default_factory=list)
    expansions: dict = field(default_factory=dict)  # fuzzy: user term -> [Alt] (all found, incl. excluded)

    @property
    def match(self) -> str:
        """Single MATCH expression when there is a positive part."""
        if self.fts and self.negative:
            return f"({self.fts}) NOT ({self.negative})"
        return self.fts


# --------------------------------------------------------------------- lexer
def _read_phrase(q: str, i: int) -> tuple[str, int]:
    """q[i] == '"'; returns (text, index after closing quote). Unterminated -> to end."""
    j = q.find('"', i + 1)
    if j < 0:
        return q[i + 1:], len(q)
    return q[i + 1:j], j + 1


def _lex(q: str) -> list[tuple]:
    toks: list[tuple] = []
    i, n = 0, len(q)
    while i < n:
        ch = q[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "(":
            toks.append(("lp", None))
            i += 1
            continue
        if ch == ")":
            toks.append(("rp",))
            i += 1
            continue
        if ch == '"':
            text, i = _read_phrase(q, i)
            prefix = i < n and q[i] == "*"
            if prefix:
                i += 1
            toks.append(("phrase", text, prefix, None))
            continue
        if ch == "-" and i + 1 < n and not q[i + 1].isspace() and q[i + 1] not in ")-":
            toks.append(("neg",))
            i += 1
            continue
        j = i
        while j < n and not q[j].isspace() and q[j] not in '()"':
            j += 1
        w = q[i:j]
        i = j
        if w.endswith(":") and len(w) > 1 and i < n and q[i] == '"':
            text, i = _read_phrase(q, i)
            prefix = i < n and q[i] == "*"
            if prefix:
                i += 1
            toks.append(("kv", w[:-1], text, True, prefix))
            continue
        if w.endswith(":") and i < n and q[i] == "(" and w[:-1].lower() in COLUMN_SCOPES:
            toks.append(("lp", COLUMN_SCOPES[w[:-1].lower()]))
            i += 1
            continue
        if w == "NEAR" and i < n and q[i] == "(":
            close = q.find(")", i)
            close = n if close < 0 else close
            toks.append(("near", q[i + 1:close]))
            i = close + 1
            continue
        if w in ("AND", "OR", "NOT"):
            toks.append(("op", w))
            continue
        m = _SIZE_RE.match(w)
        if m:
            toks.append(("size", m.group(1), m.group(2), m.group(3) or ""))
            continue
        if ":" in w:
            k, v = w.split(":", 1)
            if k and v and (k.lower() in SHORTCUTS or k.lower() in COLUMN_SCOPES or k.lower() == "sounds"):
                prefix = v.endswith("*")
                toks.append(("kv", k, v, False, prefix))
                continue
        toks.append(("word", w))
    return toks


def _phrase(text: str, prefix: bool = False, scope: str | None = None) -> str | None:
    text = text.strip().strip("*").strip()
    if not text or not _HAS_WORD.search(text):
        return None
    s = '"' + text.replace('"', '""') + '"' + ("*" if prefix else "")
    return f"{scope} : {s}" if scope else s


# --------------------------------------------------------------------- fuzzy
_FZ_EDIT = re.compile(r"^(.+?)~([0-2])?$")
_WORDISH = re.compile(r"^\w+$", re.U)
MAX_COMBOS = 64


class FuzzyContext:
    """Expansion state for one query: case connection, global toggle, excluded alternatives, results."""

    def __init__(self, con=None, global_fuzzy: bool = False, exclude=None):
        self.con = con
        self.global_fuzzy = bool(global_fuzzy)
        ex = exclude or []
        if isinstance(ex, dict):
            ex = [a for v in ex.values() for a in (v or [])]
        self.exclude = {str(x).lower() for x in ex if isinstance(x, str)}
        self.used = False
        self.error: str | None = None
        self._ex = None
        self._loaded = False

    @property
    def expander(self):
        if not self._loaded:
            self._loaded = True
            if self.con is not None:
                try:
                    from analyser.features.fuzzy import get_expander
                    self._ex = get_expander(self.con)
                except Exception as e:  # noqa: BLE001 - fuzzy must never break a search
                    self.error = f"{type(e).__name__}: {e}"
        return self._ex


def _fz_spec(raw: str, fz: "FuzzyContext | None", scoped_global: bool = True):
    """word -> (base, mode, distance, explicit) or (base, None, None, False) for a plain word."""
    w = raw.strip()
    if w.startswith("~~") and len(w) > 2:
        return w[2:], "sounds", None, True
    m = _FZ_EDIT.match(w)
    if m and not m.group(1).endswith(("~", "*")):
        return m.group(1), "edit", (int(m.group(2)) if m.group(2) else None), True
    if fz is not None and fz.global_fuzzy and scoped_global and len(w) >= 4 and _WORDISH.match(w) and not w.isdigit():
        return w, "both", None, False
    return w, None, None, False


def _fz_alts(base: str, mode, dist, label: str, fz: "FuzzyContext | None", pq: "ParsedQuery") -> list[str]:
    """[base, alternatives…] (excluded ones removed); records the expansion for the response."""
    if mode is None or fz is None:
        return [base]
    fz.used = True
    ex = fz.expander
    if ex is None or not _WORDISH.match(base):
        return [base]
    from analyser.features.fuzzy import fold
    try:
        alts = ex.expand(fz.con, base, mode, dist)
    except sqlite3.Error as e:
        fz.error = str(e)
        return [base]
    pq.expansions[label] = alts
    return [fold(base)] + [a.term for a in alts if a.term.lower() not in fz.exclude]


def _fz_group(strings: list[str], scope: str | None = None) -> str | None:
    atoms = [a for a in (_phrase(x) for x in dict.fromkeys(strings)) if a]
    if not atoms:
        return None
    body = atoms[0] if len(atoms) == 1 else "(" + " OR ".join(atoms) + ")"
    return f"{scope} : {body}" if scope else body


def _combos(lists: list[list[str]]) -> list[tuple]:
    """Cartesian product of per-word alternatives, trimming the longest lists' tails to stay <= MAX_COMBOS."""
    lists = [list(x) for x in lists]

    def size():
        n = 1
        for x in lists:
            n *= len(x)
        return n
    while size() > MAX_COMBOS:
        big = max(range(len(lists)), key=lambda i: len(lists[i]))
        lists[big].pop()
    out: list[tuple] = [()]
    for x in lists:
        out = [c + (y,) for c in out for y in x]
    return out


def _fz_phrase(text: str, prefix: bool, scope: str | None, fz, pq, force_mode=None, record=True) -> str | None:
    """A phrase whose words carry fuzzy markers -> OR of phrases (one per combination of alternatives)."""
    words = text.split()
    specs = []
    for w in words:
        base, mode, dist, _ = _fz_spec(w, None)
        if force_mode and mode is None:
            mode = force_mode
        specs.append((w, base, mode, dist))
    if not any(s[2] for s in specs):
        return _phrase(text, prefix, scope)
    lists = []
    for w, base, mode, dist in specs:
        if mode and len(base) <= 3 and force_mode and not w.startswith("~~"):
            mode = None      # sounds:"…" never expands very short words
        lists.append(_fz_alts(base, mode, dist, w if not force_mode else f"sounds:{base}", fz, pq) if mode else [base])
        if record:
            pq.terms.extend((x, False) for x in lists[-1])
    if all(len(x) == 1 for x in lists):
        return _phrase(" ".join(x[0] for x in lists), prefix, scope)
    atoms = [a for a in (_phrase(" ".join(c), prefix) for c in _combos(lists)) if a]
    if not atoms:
        return None
    body = atoms[0] if len(atoms) == 1 else "(" + " OR ".join(atoms) + ")"
    return f"{scope} : {body}" if scope else body


def _near(inner: str, terms: list, fz: "FuzzyContext | None" = None, pq: "ParsedQuery | None" = None) -> str | None:
    dist = None
    m = re.search(r",\s*(\d+)\s*$", inner)
    if m:
        dist = int(m.group(1))
        inner = inner[: m.start()]
    parts: list[list[str]] = []      # per NEAR operand: alternative phrase atoms
    pq = pq if pq is not None else ParsedQuery()
    for t in _lex(inner):
        alts = None
        if t[0] == "phrase":
            p = _phrase(t[1], t[2])
            raw, pre = t[1], t[2]
        elif t[0] == "word":
            pre = t[1].endswith("*")
            raw = t[1].rstrip("*")
            base, mode, d, _ = _fz_spec(raw, fz) if not pre else (raw, None, None, False)
            if mode or base != raw:
                alts = [a for a in (_phrase(x) for x in _fz_alts(base, mode, d, raw, fz, pq)) if a]
                terms.extend((x.strip('"'), False) for x in alts[1:])
                raw = base
            p = _phrase(raw, pre)
        elif t[0] == "kv":
            raw, pre = f"{t[1]}:{t[2]}", False
            if t[1].lower() == "sounds":
                raw = t[2]
                alts = [a for a in (_phrase(x) for x in _fz_alts(raw, "sounds", None, f"sounds:{raw}", fz, pq)) if a]
                terms.extend((x.strip('"'), False) for x in alts[1:])
            p = _phrase(raw)
        else:
            continue
        if p:
            parts.append(alts or [p])
            terms.append((raw.strip().strip("*"), pre))
    if not parts:
        return None
    if len(parts) == 1:
        return parts[0][0] if len(parts[0]) == 1 else "(" + " OR ".join(parts[0]) + ")"
    tail = f", {dist}" if dist is not None else ""
    nears = [f"NEAR({' '.join(c)}{tail})" for c in _combos(parts)]
    return nears[0] if len(nears) == 1 else "(" + " OR ".join(nears) + ")"


def _cleanup(out: list[str]) -> list[str]:
    """Remove dangling operators / empty groups / unbalanced parentheses."""
    # balance parentheses
    bal, res = 0, []
    for t in out:
        if t == ")":
            if bal == 0:
                continue
            bal -= 1
        elif t == "(" or t.endswith(": ("):
            bal += 1
        res.append(t)
    res += [")"] * bal
    changed = True
    while changed:
        changed = False
        new: list[str] = []
        for idx, t in enumerate(res):
            prev = new[-1] if new else None
            nxt = res[idx + 1] if idx + 1 < len(res) else None
            is_open = lambda x: x is not None and (x == "(" or x.endswith(": ("))  # noqa: E731
            if t in ("AND", "OR", "NOT"):
                if prev is None or prev in ("AND", "OR", "NOT") or is_open(prev) or nxt is None or nxt in (
                        ")", "AND", "OR"):
                    changed = True
                    continue
            if t == ")" and is_open(prev):
                new.pop()
                changed = True
                continue
            new.append(t)
        res = new
    return res


_SCOPED_GROUP = re.compile(r"^\w+ : \(")


def _explicit_and(out: list[str]) -> list[str]:
    """FTS5 has no implicit AND next to a parenthesised group: 'a (b OR c)' is a syntax error -> 'a AND (b OR c)'."""
    ops = ("AND", "OR", "NOT")

    def opening(x):
        return x == "(" or x.endswith(": (") or x.startswith("(") or bool(_SCOPED_GROUP.match(x))

    def closing(x):
        return x == ")" or (x.endswith(")") and not x.startswith("NEAR(")) or bool(_SCOPED_GROUP.match(x))

    res: list[str] = []
    for t in out:
        prev = res[-1] if res else None
        if prev is not None and prev not in ops and t not in ops and t != ")" and not (prev == "(" or prev.endswith(": (")) \
                and (closing(prev) or opening(t)):
            res.append("AND")
        res.append(t)
    return res


_INFIX_NEAR = re.compile(r'("[^"]+"\*?|[^\s()"]+)\s+NEAR(?:/(\d+))?\s+("[^"]+"\*?|[^\s()"]+)')


def _infix_near(q: str) -> str:
    """Rewrite analyst-style  a NEAR b  /  "x y" NEAR/5 b  into FTS5 NEAR(a b, n) (default 10)."""
    for _ in range(10):
        m = _INFIX_NEAR.search(q)
        if not m:
            break
        a, dist, b = m.group(1), m.group(2) or "10", m.group(3)
        if a.upper() in ("AND", "OR", "NOT") or b.upper() in ("AND", "OR", "NOT"):
            break
        q = q[: m.start()] + f"NEAR({a} {b}, {dist})" + q[m.end():]
    return q


def parse_query(q: str, fz: FuzzyContext | None = None) -> ParsedQuery:
    """Without `fz` (no case connection) fuzzy markers are stripped and the terms searched literally."""
    pq = ParsedQuery()
    q = (q or "").strip()
    if not q:
        return pq
    if len(q) > 10000:
        raise QueryError("Query too long")
    q = _infix_near(q)
    toks = _lex(q)
    out: list[str] = []
    negatives: list[str] = []
    depth = 0
    negate_next = False
    for idx, t in enumerate(toks):
        kind = t[0]
        atom = None
        if kind == "neg":
            negate_next = True
            continue
        if kind == "op":
            if t[1] == "NOT" and (not out or out[-1] in ("AND", "OR") or out[-1] == "(" or out[-1].endswith(": (")):
                # unary NOT: FTS5 NOT is binary -> treat like '-term'
                negate_next = True
                continue
            out.append(t[1])
            continue
        if kind == "lp":
            if negate_next and depth == 0:
                # -( ... ) at top level: collect the group into negatives
                negate_next = False
                out.append("\x00NEGGROUP")
                depth += 1
                continue
            out.append("(" if t[1] is None else f"{t[1]} : (")
            depth += 1
            continue
        if kind == "rp":
            out.append(")")
            depth = max(0, depth - 1)
            continue
        if kind == "size" or (kind == "kv" and t[1].lower() in SHORTCUTS):
            neg = negate_next
            if not neg and out and out[-1] == "NOT":      # binary NOT before a filter: "invoice NOT ext:pdf"
                out.pop()
                neg = True
            negate_next = False
            if kind == "size":
                try:
                    (pq.neg_size_ops if neg else pq.size_ops).append((t[1], parse_size(t[2], t[3])))
                except (KeyError, ValueError):
                    raise QueryError(f"Invalid size: {t[2]}{t[3]}")
                continue
            key, val, quoted = t[1].lower(), t[2], t[3]
            target = pq.neg_shortcuts if neg else pq.shortcuts
            for v in ([val] if quoted else [x for x in val.split(",") if x]):
                target.setdefault("category" if key == "cat" else key, []).append(v)
            continue
        if kind == "kv":
            key, val, quoted, prefix = t[1].lower(), t[2], t[3], t[4]
            scope = COLUMN_SCOPES.get(key)   # unknown field (e.g. subject:"...") -> search the phrase everywhere
            if key == "sounds":
                atom = _fz_phrase(val, False, None, fz, pq, force_mode="sounds", record=not negate_next)
            elif not quoted and not prefix and (_fz_spec(val, fz, scope is not None)[1]):
                base, mode, dist, _ = _fz_spec(val, fz)
                alts = _fz_alts(base, mode, dist, f"{t[1]}:{val}", fz, pq)
                atom = _fz_group(alts, scope)
                if atom and not negate_next:
                    pq.terms.extend((x, False) for x in alts)
            elif quoted and "~" in val:
                atom = _fz_phrase(val, prefix, scope, fz, pq, record=not negate_next)
            else:
                atom = _phrase(val, prefix, scope)
                if atom:
                    pq.terms.append((val.strip("*"), prefix)) if not negate_next else None
        elif kind == "phrase":
            if "~" in t[1]:
                atom = _fz_phrase(t[1], t[2], None, fz, pq, record=not negate_next)
            else:
                atom = _phrase(t[1], t[2])
                if atom and not negate_next:
                    pq.terms.append((t[1].strip(), t[2]))
        elif kind == "word":
            w = t[1]
            prefix = w.endswith("*") and len(w.strip("*")) > 0
            base, mode, dist, _ = _fz_spec(w, fz) if not prefix else (w, None, None, False)
            if mode or base != w:
                alts = _fz_alts(base, mode, dist, w, fz, pq)
                atom = _fz_group(alts)
                if atom and not negate_next:
                    pq.terms.extend((x, False) for x in alts)
            else:
                atom = _phrase(w, prefix)
                if atom and not negate_next:
                    pq.terms.append((w.strip("*"), prefix))
        elif kind == "near":
            atom = _near(t[1], pq.terms if not negate_next else [], fz, pq)
        if atom is None:
            negate_next = False
            continue
        if negate_next:
            negate_next = False
            if depth == 0:
                negatives.append(atom)
            else:
                out += ["NOT", atom]
            continue
        out.append(atom)

    # handle -( group ) collected via marker: re-lex simply by moving tokens until the matching ')'
    if "\x00NEGGROUP" in out:
        fixed: list[str] = []
        i = 0
        while i < len(out):
            if out[i] == "\x00NEGGROUP":
                lvl, j, grp = 1, i + 1, ["("]
                while j < len(out) and lvl > 0:
                    if out[j] == "(" or out[j].endswith(": ("):
                        lvl += 1
                    elif out[j] == ")":
                        lvl -= 1
                    grp.append(out[j])
                    j += 1
                if lvl > 0:
                    grp += [")"] * lvl
                g = _cleanup(grp)
                if len(g) > 2:
                    negatives.append(" ".join(g))
                i = j
                continue
            fixed.append(out[i])
            i += 1
        out = fixed

    out = _explicit_and(_cleanup(out))
    pq.fts = " ".join(out)
    if negatives:
        pq.negative = " OR ".join(negatives) if len(negatives) > 1 else negatives[0]
    return pq


# ------------------------------------------------------------------- filters
def _cat_lookup():
    cats = {c.lower(): c for c in CATEGORIES}
    groups = {g.lower(): g for g, _ in GROUPS}
    return cats, groups


def build_where(con: sqlite3.Connection, filters: dict, pq: ParsedQuery | None = None,
                include_dirs: bool = False) -> tuple[list[str], list, list[int]]:
    """Returns (where clauses on alias i, params, active keyword ids for hit counting)."""
    f = filters or {}
    w: list[str] = []
    p: list = []

    def in_clause(col: str, values: list):
        if values:
            w.append(f"{col} IN ({qmarks(len(values))})")
            p.extend(values)

    if not include_dirs and "Folder" not in str_list(f.get("category")):
        w.append("i.is_dir = 0")
    in_clause("i.category", str_list(f.get("category")))
    groups = str_list(f.get("group"))
    if groups:
        cats = [c for c in CATEGORIES if GROUP_OF[c] in groups]
        if cats:
            in_clause("i.category", cats)
        else:
            w.append("0")
    in_clause("i.ext", [e.lower().lstrip(".") for e in str_list(f.get("ext"))])
    custs = str_list(f.get("custodian"))
    if custs:
        w.append(f"i.custodian_id IN (SELECT id FROM custodians WHERE name IN ({qmarks(len(custs))}))")
        p.extend(custs)
    in_clause("i.evidence_id", int_list(f.get("evidence")))
    tags = int_list(f.get("tag"))
    if tags:
        w.append(f"i.id IN (SELECT item_id FROM item_tags WHERE tag_id IN ({qmarks(len(tags))}))")
        p.extend(tags)
    in_clause("i.status", str_list(f.get("status")))
    in_clause("i.mime", str_list(f.get("mime")))
    for eid in int_list(f.get("entity")):
        w.append("EXISTS (SELECT 1 FROM entity_hits eh WHERE eh.entity_id = ? AND eh.item_id = i.id)")
        p.append(eid)
    etypes = str_list(f.get("entity_type"))
    if etypes:
        w.append("EXISTS (SELECT 1 FROM entity_hits eh JOIN entities e ON e.id = eh.entity_id "
                 f"WHERE eh.item_id = i.id AND e.type IN ({qmarks(len(etypes))}))")
        p.extend(etypes)
    kw_ids: list[int] = []
    lists = int_list(f.get("keyword_list"))
    if lists:
        kw_ids += [r[0] for r in con.execute(
            f"SELECT id FROM keywords WHERE list_id IN ({qmarks(len(lists))})", lists)]
    kws = int_list(f.get("keyword"))
    kw_ids += kws
    if lists or kws:
        if kw_ids:
            w.append(f"i.id IN (SELECT item_id FROM keyword_hits WHERE keyword_id IN ({qmarks(len(kw_ids))}))")
            p.extend(kw_ids)
        else:
            w.append("0")
    date_field = f.get("date_field") or "doc_time"
    dexpr = {"doc_time": "COALESCE(i.doc_time, i.mtime)", "mtime": "i.mtime", "ctime": "i.ctime",
             "sent_at": "(SELECT sent_at FROM emails em WHERE em.item_id = i.id)"}.get(date_field)
    if dexpr is None:
        raise HTTPException(400, f"Invalid date_field: {date_field}")
    df = time_param(f.get("date_from"), "date_from")
    dt = time_param(f.get("date_to"), "date_to", end=True)
    if df is not None:
        w.append(f"{dexpr} >= ?")
        p.append(df)
    if dt is not None:
        w.append(f"{dexpr} <= ?")
        p.append(dt)
    if f.get("size_min") is not None:
        w.append("i.size >= ?")
        p.append(int(f["size_min"]))
    if f.get("size_max") is not None:
        w.append("i.size <= ?")
        p.append(int(f["size_max"]))
    if f.get("in_archive") is not None:
        w.append("i.archive_depth > 0" if f["in_archive"] else "i.archive_depth = 0")
    if f.get("has_text") is not None:
        w.append("i.text_len > 0" if f["has_text"] else "i.text_len = 0")
    if f.get("ext_mismatch") is not None:
        w.append("i.ext_mismatch = ?")
        p.append(1 if f["ext_mismatch"] else 0)
    if f.get("hide_duplicates"):
        w.append("i.is_duplicate = 0")
    if f.get("deleted") is not None:
        w.append(_DELETED_SQL(con) if f["deleted"] else f"NOT ({_DELETED_SQL(con)})")
    if f.get("listed_only") is not None:
        w.append(_LISTED_SQL if f["listed_only"] else f"NOT {_LISTED_SQL}")
    hcats = str_list(f.get("hash_category"))
    if hcats:
        w.append(f"i.id IN (SELECT item_id FROM hash_hits WHERE category IN ({qmarks(len(hcats))}))")
        p.extend(hcats)
    if f.get("hide_known_good"):
        # known-good (e.g. NSRL) items are hidden - unless they also hit any other set (never hide known-bad)
        w.append("i.id NOT IN (SELECT item_id FROM hash_hits WHERE category = 'known_good' "
                 "EXCEPT SELECT item_id FROM hash_hits WHERE category <> 'known_good')")
    for key, col in (("family_id", "i.family_id"), ("parent_id", "i.parent_id"),
                     ("near_dup_group", "i.near_dup_group")):
        if f.get(key) is not None:
            w.append(f"{col} = ?")
            p.append(int(f[key]))
    if f.get("thread_id") is not None:
        w.append("i.id IN (SELECT item_id FROM emails WHERE thread_id = ?)")
        p.append(int(f["thread_id"]))
    for pid in int_list(f.get("person")):   # examiner-defined person (analyser/features/persons.py)
        w.append("i.id IN (SELECT item_id FROM person_items WHERE person_id = ?)")
        p.append(pid)
    _address_where(con, f, w, p)
    if f.get("sig_status") is not None or f.get("deleted_status") is not None or f.get("metacarved") is not None:
        from analyser.features.recovery import search_filters as _recovery_filters   # signature / deleted status
        _recovery_filters(f, w, p)
    if f.get("key_evidence"):   # starred items: the item itself OR any of its artifacts (features/key_evidence.py)
        w.append("i.id IN (SELECT item_id FROM key_evidence WHERE item_id IS NOT NULL)" if _has_table(con, "key_evidence") else "0")
    ids = int_list(f.get("ids"))
    if f.get("ids") is not None:
        if ids:
            w.append(f"i.id IN ({qmarks(len(ids))})")
            p.extend(ids)
        else:
            w.append("0")

    if pq is not None:
        _shortcut_where(con, pq, w, p)
    return w, p, kw_ids


def _has_table(con, name: str) -> bool:
    try:
        return bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone())
    except sqlite3.Error:
        return False


_LISTED_SQL = "COALESCE(json_extract(i.meta, '$.processing') = 'listed_only', 0)"


def has_fs_meta(con) -> bool:
    try:
        return bool(con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='fs_meta'").fetchone())
    except sqlite3.Error:
        return False


def _DELETED_SQL(con) -> str:   # noqa: N802
    """items flagged deleted by image ingest (fs_meta, analyser/core/schema_image.sql); none if no such table."""
    return "i.id IN (SELECT item_id FROM fs_meta WHERE deleted = 1)" if has_fs_meta(con) else "0"


# ------------------------------------------------------- e-mail address filters
def recipient_cols(f: dict) -> list[str]:
    """emails columns searched for recipients: filters.recipient_fields (subset of to/cc/bcc), default all three."""
    raw = [x.lower() for x in str_list(f.get("recipient_fields"))]
    bad = [x for x in raw if x not in RECIPIENT_FIELDS]
    if bad:
        raise HTTPException(400, f"Invalid recipient_fields: {', '.join(bad)} (expected to, cc, bcc)")
    return [RECIPIENT_FIELDS[k] for k in RECIPIENT_FIELDS if not raw or k in raw]


def _recipient_sql(cols: list[str], cond: str) -> str:
    """item ids of e-mails with a recipient (in one of cols) satisfying cond on j.value."""
    if not cols:
        return "SELECT NULL WHERE 0"
    return " UNION ".join(f"SELECT em.item_id FROM emails em, json_each(COALESCE(em.{c},'[]')) j WHERE {cond}"
                          for c in cols)


def expand_addresses(con: sqlite3.Connection, addrs: list[str]) -> dict[str, list[str]]:
    """Each address -> all e-mail addresses of the same person (identity resolution, analyser.api.identity)."""
    from .identity import identities
    idt = identities(con)
    out: dict[str, list[str]] = {}
    for a in addrs:
        cid = idt.resolve(a)
        pool = set(idt.members.get(cid, ())) | set(idt.aliases.get(cid, ())) | {cid}
        same = sorted({x.lower().strip("<>") for x in pool if "@" in x} | {a})
        out[a] = same
    return out


def _addr_values(con, f: dict, key: str) -> list[str]:
    vals = list(dict.fromkeys(x.strip().lower().strip("<>") for x in str_list(f.get(key)) if x.strip()))
    if vals and f.get("merge_identities"):
        exp = expand_addresses(con, vals)
        vals = list(dict.fromkeys(a for v in vals for a in exp[v]))
    return vals


def _address_where(con, f: dict, w: list, p: list):
    """from[] / to[] / participant[]: several values = OR within the list; the lists combine with AND.
    to[] / participant[] look at the recipient_fields (default to + cc + bcc). to_mode 'all' = every listed
    recipient must be on the message. merge_identities expands each address to the person's other addresses."""
    cols = recipient_cols(f) if (f.get("to") or f.get("participant") or f.get("recipient_fields")) else []
    froms = _addr_values(con, f, "from")
    if froms:
        w.append(f"i.id IN (SELECT item_id FROM emails WHERE from_addr IN ({qmarks(len(froms))}))")
        p.extend(froms)
    tos = _addr_values(con, f, "to")
    if tos:
        if str(f.get("to_mode") or "any").lower() == "all":
            groups = [[v] for v in dict.fromkeys(x.strip().lower() for x in str_list(f.get("to")))]
            if f.get("merge_identities"):
                exp = expand_addresses(con, [g[0] for g in groups])
                groups = [exp[g[0]] for g in groups]
            for g in groups:
                w.append(f"i.id IN ({_recipient_sql(cols, f'j.value IN ({qmarks(len(g))})')})")
                p.extend(g * len(cols))
        else:
            w.append(f"i.id IN ({_recipient_sql(cols, f'j.value IN ({qmarks(len(tos))})')})")
            p.extend(tos * len(cols))
    parts = _addr_values(con, f, "participant")
    if parts:
        q = qmarks(len(parts))
        sub = f"SELECT item_id FROM emails WHERE from_addr IN ({q})"
        if cols:
            sub += " UNION " + _recipient_sql(cols, f"j.value IN ({q})")
        w.append(f"i.id IN ({sub})")
        p.extend(parts * (1 + len(cols)))


def _shortcut_where(con, pq: ParsedQuery, w: list, p: list):
    _shortcut_clauses(con, pq.shortcuts, pq.size_ops, w, p)
    # excluded filters: each value separately, NULL-safe (an item without the attribute is kept)
    negs = [({k: [v]}, []) for k, vals in pq.neg_shortcuts.items() for v in vals] + \
        [({}, [op]) for op in pq.neg_size_ops]
    for sc, ops in negs:
        w2: list = []
        p2: list = []
        _shortcut_clauses(con, sc, ops, w2, p2)
        if w2:
            w.append("NOT COALESCE((" + " AND ".join(w2) + "), 0)")
            p.extend(p2)


def _hash_clause(values: list[str], w: list, p: list):
    cats: list[str] = []
    for v in values:
        lv = v.lower().strip().replace("-", "_")
        if lv in ("any", "yes", "true", "all", "hit", "hits"):
            cats = list(HASH_CATEGORIES)
            break
        if lv in ("none", "no", "false"):
            w.append("i.id NOT IN (SELECT item_id FROM hash_hits)")
            continue
        if lv not in _HASH_ALIASES:
            raise QueryError(f"hash: expects known_bad, known_good, alert, custom, any or none - got {v!r}")
        if _HASH_ALIASES[lv] not in cats:
            cats.append(_HASH_ALIASES[lv])
    if cats:
        w.append(f"i.id IN (SELECT item_id FROM hash_hits WHERE category IN ({qmarks(len(cats))}))")
        p.extend(cats)


def _shortcut_clauses(con, sc: dict, size_ops: list, w: list, p: list):
    cats, groups = _cat_lookup()
    if "ext" in sc:
        exts = [e.lower().lstrip(".") for e in sc["ext"]]
        w.append(f"i.ext IN ({qmarks(len(exts))})")
        p.extend(exts)
    if "category" in sc:
        wanted = []
        for v in sc["category"]:
            lv = v.lower().strip()
            if lv in cats:
                wanted.append(cats[lv])
            elif lv in groups:
                wanted += [c for c in CATEGORIES if GROUP_OF[c] == groups[lv]]
            else:  # forgiving: prefix / plural match ("emails", "pic", "web")
                wanted += [c for c in CATEGORIES if c.lower().startswith(lv.rstrip("s")) or lv.rstrip("s") in c.lower()]
        if wanted:
            w.append(f"i.category IN ({qmarks(len(wanted))})")
            p.extend(wanted)
        else:
            w.append("0")
    rcols = list(RECIPIENT_FIELDS.values())
    for key in ("from", "to", "participant"):
        if key in sc:   # from:a,b (comma list) = OR; substring match on address (and sender display name)
            ors = []
            for v in sc[key]:
                v = v.strip().lower()
                if not v:
                    continue
                like = f"%{v}%"
                frm = "SELECT item_id FROM emails WHERE from_addr LIKE ? OR lower(from_name) LIKE ?"
                rcp = _recipient_sql(rcols, "j.value LIKE ?")
                if key == "from":
                    ors.append(f"i.id IN ({frm})")
                    p += [like, like]
                elif key == "to":
                    ors.append(f"i.id IN ({rcp})")
                    p += [like] * len(rcols)
                else:
                    ors.append(f"i.id IN ({frm} UNION {rcp})")
                    p += [like, like] + [like] * len(rcols)
            if ors:
                w.append("(" + " OR ".join(ors) + ")")
    if "custodian" in sc:
        ors = []
        for v in sc["custodian"]:
            ors.append("lower(name) LIKE ?")
            p.append(f"%{v.lower()}%")
        w.append(f"i.custodian_id IN (SELECT id FROM custodians WHERE {' OR '.join(ors)})")
    if "tag" in sc:
        names = [v.lower() for v in sc["tag"]]
        w.append(f"i.id IN (SELECT it.item_id FROM item_tags it JOIN tags t ON t.id = it.tag_id "
                 f"WHERE lower(t.name) IN ({qmarks(len(names))}))")
        p.extend(names)
    if "status" in sc:
        st = [v.lower() for v in sc["status"]]
        w.append(f"i.status IN ({qmarks(len(st))})")
        p.extend(st)
    if "lang" in sc:
        lg = [v.lower() for v in sc["lang"]]
        w.append(f"lower(i.lang) IN ({qmarks(len(lg))})")
        p.extend(lg)
    for v in sc.get("dup", []):
        v = v.lower()
        if v in ("no", "false", "0", "hide", "none"):
            w.append("i.is_duplicate = 0")
        elif v in ("yes", "true", "1", "only"):
            w.append("i.is_duplicate = 1")
        else:
            raise QueryError(f"dup: expects yes or no, got {v!r}")
    for v in sc.get("in", []):
        if v.lower() in ("archive", "archives", "container"):
            w.append("i.archive_depth > 0")
        elif v.lower() in ("email", "emails", "attachment"):
            w.append("i.family_id IS NOT NULL AND i.family_id <> i.id AND i.family_id IN (SELECT item_id FROM emails)")
        else:
            raise QueryError(f"in: expects archive or email, got {v!r}")
    for key in ("has", "is"):
        for v in sc.get(key, []):
            v = v.lower()
            if v == "text":
                w.append("i.text_len > 0")
            elif v in ("attachment", "attachments"):
                w.append("i.id IN (SELECT item_id FROM emails WHERE attachment_count > 0)")
            elif v in ("tag", "tagged"):
                w.append("i.id IN (SELECT item_id FROM item_tags)")
            elif v in ("duplicate", "dup"):
                w.append("i.is_duplicate = 1")
            elif v in ("mismatch", "ext_mismatch"):
                w.append("i.ext_mismatch = 1")
            elif v in ("ocr", "ocred", "ocrd"):
                w.append("json_extract(i.meta, '$.ocr.pages_ocr') > 0")
            elif v in ("scanned", "scan"):
                w.append("(json_extract(i.meta, '$.scanned_pages') > 0 OR json_extract(i.meta, '$.no_text_layer'))")
            elif v in ("needs_ocr", "no_ocr", "ocr_unavailable"):
                w.append("json_extract(i.meta, '$.ocr_unavailable')")
            elif v in ("deleted", "recovered") and key == "is":
                w.append(_DELETED_SQL(con))
            elif v in ("listed", "listed_only") and key == "is":
                w.append(_LISTED_SQL)
            elif v in ("encrypted", "corrupt", "limit", "unsupported", "error"):
                w.append("i.status = ?")
                p.append(v)
            else:
                raise QueryError(f"Unknown {key}: value {v!r}")
    for key, op in (("after", ">="), ("before", "<=")):
        for v in sc.get(key, []):
            try:
                t = parse_time(v, end_of_period=(key == "before"))
            except (ValueError, TypeError, OverflowError):
                raise QueryError(f"Invalid date in {key}:{v}")
            w.append(f"COALESCE(i.doc_time, i.mtime) {op} ?")
            p.append(t)
    if "hash" in sc:
        _hash_clause(sc["hash"], w, p)
    for op, n in size_ops:
        w.append(f"i.size {'=' if op in ('=', ':') else op} ?")
        p.append(n)


# ---------------------------------------------------------------- execution
def _fts_error(e: Exception) -> str:
    msg = str(e)
    msg = msg.replace("fts5: ", "")
    return f"Invalid query: {msg}"


def snippet_html(raw: str | None) -> str:
    if not raw:
        return ""
    s = re.sub(r"\s+", " ", raw).strip()
    return html.escape(s, quote=False).replace(SNIP_START, "<mark>").replace(SNIP_END, "</mark>")


def _facets(con: sqlite3.Connection) -> dict:
    """All facets over temp._m. One grouped scan for the per-row dimensions, then tags and entity types."""
    band_case = " ".join(f"WHEN size < {mx} THEN {i}" for i, (_, _, _, mx) in enumerate(SIZE_BANDS) if mx is not None)
    agg = {k: {} for k in ("category", "ext", "custodian_id", "status", "year", "band")}
    for cat, ext, cust, status, year, band, n in con.execute(
            f"SELECT category, COALESCE(ext, ''), custodian_id, status, strftime('%Y', dt, 'unixepoch'), "
            f"CASE WHEN size IS NULL THEN NULL {band_case} ELSE {len(SIZE_BANDS) - 1} END, COUNT(*) "
            f"FROM temp._m GROUP BY 1, 2, 3, 4, 5, 6"):
        for k, v in (("category", cat or "Unknown"), ("ext", ext), ("custodian_id", cust), ("status", status),
                     ("year", year), ("band", band)):
            if v is not None:
                agg[k][v] = agg[k].get(v, 0) + n
    top = lambda d: sorted(d.items(), key=lambda kv: (-kv[1], str(kv[0])))  # noqa: E731
    fac: dict = {"category": [{"value": k, "count": n} for k, n in top(agg["category"])]}
    grp: dict[str, int] = {}
    for k, n in agg["category"].items():
        g = GROUP_OF.get(k, "Other")
        grp[g] = grp.get(g, 0) + n
    fac["group"] = [{"value": g, "count": grp[g]} for g, _ in GROUPS if g in grp]
    fac["ext"] = [{"value": k, "label": "." + k if k else "(none)", "count": n} for k, n in top(agg["ext"])[:30]]
    names = {r[0]: r[1] for r in con.execute("SELECT id, name FROM custodians")}
    fac["custodian"] = [{"value": names.get(k, str(k)), "count": n} for k, n in top(agg["custodian_id"])]
    fac["status"] = [{"value": k, "count": n} for k, n in top(agg["status"])]
    fac["tag"] = [{"value": str(r[0]), "label": r[1], "count": r[2]} for r in con.execute(
        "SELECT t.id, t.name, COUNT(*) FROM item_tags it JOIN temp._m m ON m.id = it.item_id "
        "JOIN tags t ON t.id = it.tag_id GROUP BY t.id ORDER BY 3 DESC")]
    fac["year"] = [{"value": k, "count": agg["year"][k]} for k in sorted(agg["year"])]
    fac["entity_type"] = [{"value": r[0], "count": r[1]} for r in con.execute(
        "SELECT e.type, COUNT(DISTINCT h.item_id) FROM temp._m m JOIN entity_hits h ON h.item_id = m.id "
        "JOIN entities e ON e.id = h.entity_id GROUP BY e.type ORDER BY 2 DESC")]
    fac["size_band"] = [{"value": v, "label": lab, "count": agg["band"][i]}
                        for i, (v, lab, _, _) in enumerate(SIZE_BANDS) if i in agg["band"]]
    try:   # present only when the result has hash-set hits (absent = none)
        hc = [{"value": r[0], "label": HASH_CATEGORY_LABEL.get(r[0], r[0]), "count": r[1]} for r in con.execute(
            "SELECT h.category, COUNT(DISTINCT h.item_id) FROM temp._m m JOIN hash_hits h ON h.item_id = m.id "
            f"GROUP BY h.category ORDER BY {hash_cat_order('h.category')}")]
    except sqlite3.OperationalError:     # case database without the v2 tables
        hc = []
    if hc:
        fac["hash_category"] = hc
    if has_fs_meta(con):    # only when the case has deleted (recovered) items in this result
        n = con.execute("SELECT COUNT(*) FROM temp._m m WHERE m.id IN (SELECT item_id FROM fs_meta WHERE deleted = 1)"
                        ).fetchone()[0]
        if n:
            fac["deleted"] = [{"value": "deleted", "label": "Deleted", "count": n}]
    listed = con.execute("SELECT COUNT(*) FROM temp._m m JOIN items i ON i.id = m.id WHERE "
                         + _LISTED_SQL).fetchone()[0]
    if listed:
        total = con.execute("SELECT COUNT(*) FROM temp._m").fetchone()[0]
        fac["processing"] = [{"value": "listed_only", "label": "Listed only", "count": listed},
                             {"value": "processed", "label": "Processed", "count": total - listed}]
    try:   # signature analysis / deleted-file status facets (analyser/features/recovery.py)
        from analyser.features.recovery import search_facets as _recovery_facets
        fac.update(_recovery_facets(con))
    except (ImportError, sqlite3.OperationalError):
        pass
    return fac


# ------------------------------------------------------ e-mail address facets
def address_labels(con: sqlite3.Connection, addrs: list[str]) -> dict[str, str]:
    """Display name per address: most frequent From display name, else the identity-resolved person label."""
    out: dict[str, str] = {}
    counts: dict[str, dict[str, int]] = {}
    for i in range(0, len(addrs), 500):
        chunk = addrs[i:i + 500]
        for a, nm, n in con.execute(
                f"SELECT from_addr, from_name, COUNT(*) FROM emails WHERE from_addr IN ({qmarks(len(chunk))}) "
                "AND from_name IS NOT NULL AND from_name <> '' GROUP BY 1, 2", chunk):
            if "@" not in nm:
                counts.setdefault(a, {})[nm.strip()] = counts.get(a, {}).get(nm.strip(), 0) + n
    for a, d in counts.items():
        out[a] = sorted(d, key=lambda k: (-d[k], k))[0]
    missing = [a for a in addrs if a not in out]
    if missing:
        try:
            from .identity import identities
            idt = identities(con)
            for a in missing:
                lab = idt.labels.get(idt.resolve(a))
                if lab and "@" not in lab and lab != a:
                    out[a] = lab
        except sqlite3.Error:
            pass
    return out


def address_facet(con: sqlite3.Connection, source: str, role: str, cols: list[str], limit: int = ADDRESS_FACET_LIMIT,
                  q: str | None = None, params: list | None = None) -> tuple[list[dict], int]:
    """Sender (from_addr) or recipient (cols of to/cc/bcc) addresses of the e-mails among `source` (SQL yielding
    an `id` column). Returns (top entries {value, label, count} by count desc then address, distinct total)."""
    params = list(params or [])
    if role == "sender":
        sql = (f"SELECT e.from_addr, COUNT(*) FROM ({source}) m JOIN emails e ON e.item_id = m.id "
               "WHERE e.from_addr IS NOT NULL AND e.from_addr <> '' GROUP BY 1")
        args = params
    elif role == "recipient":
        if not cols:
            return [], 0
        union = " UNION ALL ".join(f"SELECT m.id AS id, j.value AS a FROM ({source}) m JOIN emails e ON e.item_id = m.id, "
                                   f"json_each(COALESCE(e.{c},'[]')) j" for c in cols)
        sql = f"SELECT a, COUNT(DISTINCT id) FROM ({union}) WHERE a IS NOT NULL AND a <> '' GROUP BY a"
        args = params * len(cols)
    else:
        raise HTTPException(400, "role must be sender or recipient")
    rows = sorted(((str(a), n) for a, n in con.execute(sql, args)), key=lambda r: (-r[1], r[0]))
    total = len(rows)
    if q:
        ql = q.strip().lower()
        labels = address_labels(con, [a for a, _ in rows])
        rows = [r for r in rows if ql in r[0].lower() or ql in labels.get(r[0], "").lower()]
        total = len(rows)
        rows = rows[:limit]
    else:
        rows = rows[:limit]
        labels = address_labels(con, [a for a, _ in rows])
    return [dict({"value": a, "count": n}, **({"label": labels[a]} if a in labels else {})) for a, n in rows], total


def _address_facets(con: sqlite3.Connection, req: dict) -> tuple[dict, dict]:
    """sender / recipient facets for the current result; each ignores its own filter (multi-select facets)."""
    if not con.execute("SELECT 1 FROM temp._m m JOIN emails e ON e.item_id = m.id LIMIT 1").fetchone():
        return {}, {}
    f = req.get("filters") or {}
    limit = max(1, min(1000, int(req.get("facet_limit") or ADDRESS_FACET_LIMIT)))
    cols = recipient_cols(f)
    fac, totals = {}, {}
    for role, key in (("sender", "from"), ("recipient", "to")):
        table = "_m"
        if f.get(key):
            sub = dict(req, filters={k: v for k, v in f.items() if k != key})
            _materialise(con, sub, "_mf")
            table = "_mf"
        try:
            fac[role], totals[role] = address_facet(con, f"SELECT id FROM temp.{table}", role, cols, limit)
        finally:
            if table == "_mf":
                con.execute("DROP TABLE IF EXISTS temp._mf")
    return fac, totals


# Facet/total cache: paging, re-sorting and repeated identical searches skip the facet scan.
_FACET_CACHE: "OrderedDict[tuple, tuple]" = OrderedDict()
_FACET_LOCK = threading.Lock()
_FACET_MAX = 64


def _db_version(db_file: str | None) -> tuple:
    if not db_file:
        return ()
    out = []
    for suffix in ("", "-wal"):
        try:
            st = os.stat(db_file + suffix)
            out += [st.st_mtime_ns, st.st_size]
        except OSError:
            out += [0, 0]
    return tuple(out)


def _cache_key(con, req: dict) -> tuple | None:
    try:
        db_file = con.execute("PRAGMA database_list").fetchone()[2]
    except sqlite3.Error:
        return None
    if not db_file:
        return None
    k = {key: req.get(key) for key in ("q", "filters", "include_dirs", "facet_limit", "fuzzy", "exclude_alts")}
    return db_file, _db_version(db_file), json.dumps(k, sort_keys=True, default=str)


def matching_ids(con: sqlite3.Connection, req: dict, limit: int | None = None) -> list[int]:
    """All matching item ids (for export / bulk tagging); raises QueryError."""
    _materialise(con, req)
    sql = "SELECT id FROM temp._m ORDER BY id"
    if limit:
        sql += f" LIMIT {int(limit)}"
    ids = [r[0] for r in con.execute(sql)]
    con.execute("DROP TABLE IF EXISTS temp._m")
    return ids


def fuzzy_context(con, req: dict) -> FuzzyContext:
    return FuzzyContext(con, bool(req.get("fuzzy")), req.get("exclude_alts"))


def _materialise(con: sqlite3.Connection, req: dict, table: str = "_m",
                 fz: FuzzyContext | None = None) -> tuple[ParsedQuery, list[int]]:
    q = (req.get("q") or "").strip()
    pq = parse_query(q, fz if fz is not None else fuzzy_context(con, req))
    filters = req.get("filters") or {}
    w, p, kw_ids = build_where(con, filters, pq, bool(req.get("include_dirs")))
    if kw_ids:
        hits = (f"(SELECT SUM(count) FROM keyword_hits kh WHERE kh.item_id = i.id "
                f"AND kh.keyword_id IN ({qmarks(len(kw_ids))}))")
        hp = list(kw_ids)
    else:
        hits, hp = "NULL", []
    if pq.negative and not pq.fts:
        w.append("i.id NOT IN (SELECT rowid FROM fts_items WHERE fts_items MATCH ?)")
        p.append(pq.negative)
    cols = ("i.id AS id, {score} AS score, i.name AS name, i.category AS category, i.ext AS ext, "
            "i.custodian_id AS custodian_id, i.status AS status, i.size AS size, i.mtime AS mtime, "
            "i.doc_time AS doc_time, COALESCE(i.doc_time, i.mtime) AS dt, " + hits + " AS hits")
    con.execute(f"DROP TABLE IF EXISTS temp.{table}")
    if pq.match:
        sql = (f"CREATE TEMP TABLE {table} AS SELECT {cols.format(score='-' + BM25)} FROM fts_items "
               f"JOIN items i ON i.id = fts_items.rowid WHERE fts_items MATCH ?"
               + "".join(f" AND {c}" for c in w))
        params = hp + [pq.match] + p
    else:
        sql = (f"CREATE TEMP TABLE {table} AS SELECT {cols.format(score='0.0')} FROM items i"
               + (" WHERE " + " AND ".join(w) if w else ""))
        params = hp + p
    try:
        con.execute(sql, params)
    except sqlite3.OperationalError as e:
        m = str(e)
        if "fts5" in m or "syntax" in m or "MATCH" in m or "no such column" in m:
            raise QueryError(_fts_error(e))
        raise
    return pq, kw_ids


def run_search(con: sqlite3.Connection, req: dict) -> dict:
    t0 = time.perf_counter()
    page = max(1, int(req.get("page") or 1))
    page_size = min(MAX_PAGE_SIZE, max(1, int(req.get("page_size") or 100)))
    base = {"total": 0, "took_ms": 0, "page": page, "page_size": page_size, "items": []}
    fz = fuzzy_context(con, req)
    try:
        pq, kw_ids = _materialise(con, req, fz=fz)
    except QueryError as e:
        base["query_error"] = str(e)
        base["took_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return base
    if fz.used:
        base.update(fuzzy_response(con, pq, fz))
    try:
        total = con.execute("SELECT COUNT(*) FROM temp._m").fetchone()[0]
        sort = req.get("sort") or {}
        sfield = sort.get("field") or ("score" if pq.match else None)
        sdir = "ASC" if str(sort.get("dir") or "").lower() == "asc" else "DESC"
        if sfield == "score" and not pq.match:
            sfield = None
        if sfield == "hits" and not kw_ids:
            sfield = "score" if pq.match else None
        if sfield is None:
            order = "id ASC" if not sort.get("dir") else f"id {sdir}"
        else:
            col = SORT_FIELDS.get(sfield)
            if col is None:
                raise HTTPException(400, f"Invalid sort field: {sfield}")
            nulls = "" if sfield in ("name", "category", "ext", "score") else \
                f"{col} IS NULL, " if sfield in ("from", "to") else f"{col.split()[0]} IS NULL, "
            tie = f"{SORT_TIEBREAK[sfield]} {sdir}, " if sfield in SORT_TIEBREAK else ""
            order = f"{nulls}{col} {sdir}, {tie}id ASC"
        rows = con.execute(f"SELECT id, score, hits FROM temp._m ORDER BY {order} LIMIT ? OFFSET ?",
                           (page_size, (page - 1) * page_size)).fetchall()
        ids = [r[0] for r in rows]
        items = summaries(con, ids)
        extra = {r[0]: r for r in rows}
        if pq.match and ids:
            # one FTS pass bounded by the page's rowid range; '+rowid IN' keeps the IN out of FTS5 (which would
            # otherwise re-run the MATCH per id - very slow for prefix queries)
            snips = dict(con.execute(
                f"SELECT rowid, snippet(fts_items, -1, ?, ?, '…', 24) FROM fts_items WHERE fts_items MATCH ? "
                f"AND rowid >= ? AND rowid <= ? AND +rowid IN ({qmarks(len(ids))})",
                (SNIP_START, SNIP_END, pq.match, min(ids), max(ids), *ids)).fetchall())
            for it in items:
                it["snippet"] = snippet_html(snips.get(it["id"], ""))
                it["score"] = round(extra[it["id"]][1] or 0.0, 4)
        if kw_ids:
            for it in items:
                it["hit_count"] = extra[it["id"]][2] or 0
        res = dict(base, total=total, items=items)
        if req.get("facets", True):
            key = _cache_key(con, req)
            with _FACET_LOCK:
                hit = _FACET_CACHE.get(key) if key else None
                if hit:
                    _FACET_CACHE.move_to_end(key)
            if hit and hit[0] == total:
                res["facets"], ftot = hit[1], hit[2]
            else:
                res["facets"] = _facets(con)
                afac, ftot = _address_facets(con, req)
                res["facets"].update(afac)
                if key:
                    with _FACET_LOCK:
                        _FACET_CACHE[key] = (total, res["facets"], ftot)
                        while len(_FACET_CACHE) > _FACET_MAX:
                            _FACET_CACHE.popitem(last=False)
            if ftot:
                res["facet_totals"] = ftot
        f = req.get("filters") or {}
        if f.get("merge_identities"):
            sel = list(dict.fromkeys(x.strip().lower() for k in ("from", "to", "participant") for x in str_list(f.get(k))))
            if sel:
                exp = expand_addresses(con, sel)
                res["address_aliases"] = {a: [x for x in v if x != a] for a, v in exp.items()}
    finally:
        con.execute("DROP TABLE IF EXISTS temp._m")
        con.execute("DROP TABLE IF EXISTS temp._mf")
    res["took_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    return res


def fuzzy_response(con, pq: ParsedQuery, fz: FuzzyContext) -> dict:
    """expansions {user term: [alternative…]} (every alternative found, excluded ones included so they can be
    re-ticked), expansion_info with the reason / distance / document frequency, and the index state."""
    out: dict = {"expansions": {}, "expansion_info": {}}
    for label, alts in pq.expansions.items():
        out["expansions"][label] = [a.term for a in alts]
        out["expansion_info"][label] = [dict(a.as_dict(), excluded=a.term.lower() in fz.exclude) for a in alts]
    try:
        from analyser.features.fuzzy import status
        out["fuzzy_index"] = status(con)
    except Exception:  # noqa: BLE001
        out["fuzzy_index"] = {"built": False}
    if fz.error:
        out["fuzzy_index"]["error"] = fz.error
    return out


# ------------------------------------------------------------- highlighting
def highlight_terms(q: str) -> list[tuple[str, bool]]:
    try:
        return parse_query(q).terms
    except QueryError:
        return []


def highlight_offsets(text: str, q: str, limit: int = 5000) -> list[list[int]]:
    """Case-insensitive term/phrase occurrences as [start, end) in UTF-16 code units (JS string indices)."""
    terms = highlight_terms(q)
    if not terms or not text:
        return []
    pats = []
    for t, prefix in terms:
        words = re.findall(r"\w+", t)
        if not words:
            continue
        pat = r"\W+".join(re.escape(x) for x in words)
        pats.append(r"(?<!\w)" + pat + (r"\w*" if prefix else r"(?!\w)"))
    if not pats:
        return []
    rx = re.compile("|".join(f"(?:{x})" for x in pats), re.I)
    spans = []
    for m in rx.finditer(text):
        spans.append([m.start(), m.end()])
        if len(spans) >= limit:
            break
    if spans and re.search("[\U00010000-\U0010FFFF]", text):
        # convert code-point offsets to UTF-16 offsets
        astral = [m.start() for m in re.finditer("[\U00010000-\U0010FFFF]", text)]
        import bisect
        spans = [[s + bisect.bisect_left(astral, s), e + bisect.bisect_left(astral, e)] for s, e in spans]
    return spans


def fts_expression(q: str) -> str:
    """Translate user query (no shortcuts expected) into a MATCH expression for other FTS tables."""
    pq = parse_query(q)
    if pq.fts:
        return pq.match
    return ""
