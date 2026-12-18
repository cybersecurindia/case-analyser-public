"""Keyword-list matcher: Aho-Corasick for literal terms, `re` for regex terms.

Literal terms match on word boundaries: a hit must not be embedded inside a
larger alphanumeric word. A trailing '*' allows a prefix match ("launder*"),
a leading '*' allows a suffix match ("*coin").
"""
from __future__ import annotations

import unicodedata

import re
from typing import Optional

try:
    import ahocorasick  # pyahocorasick
except Exception:  # pragma: no cover
    ahocorasick = None

REGEX_SCAN_CAP = 2_000_000      # chars scanned per regex keyword


def _wordch(c: str) -> bool:
    """Part of a word for literal-term boundaries: letters/digits, combining marks (Indic vowel signs, virama,
    nukta: categories Mn/Mc) and ZWJ/ZWNJ - so 'माल' does not match inside 'मालिक' and terms ending in a vowel
    sign keep their boundary."""
    if c.isalnum():
        return True
    if c in "\u200c\u200d":
        return True
    return unicodedata.category(c) in ("Mn", "Mc")
SNIPPET = 160


def _lower_same_len(text: str) -> str:
    low = text.lower()
    if len(low) == len(text):
        return low
    return "".join(c.lower() if len(c.lower()) == 1 else c for c in text)


def _snippet(text: str, start: int, end: int, width: int = SNIPPET) -> str:
    pad = max(0, (width - (end - start)) // 2)
    a, b = max(0, start - pad), min(len(text), end + pad)
    s = " ".join(text[a:b].split())
    return ("…" if a > 0 else "") + s + ("…" if b < len(text) else "")


class Matcher:
    def __init__(self, keywords: list[dict]):
        self._ci = None   # case-insensitive automaton
        self._cs = None   # case-sensitive automaton
        self._regex: list[tuple[int, re.Pattern]] = []
        self.errors: dict[int, str] = {}
        ci_words: dict[str, list] = {}
        cs_words: dict[str, list] = {}
        for kw in keywords or []:
            try:
                kid = int(kw["id"])
                term = str(kw.get("term") or "")
            except Exception:
                continue
            cs = bool(kw.get("case_sensitive"))
            if not term.strip():
                continue
            if kw.get("is_regex"):
                try:
                    flags = re.MULTILINE | (0 if cs else re.IGNORECASE)
                    self._regex.append((kid, re.compile(term, flags)))
                except re.error as e:
                    self.errors[kid] = str(e)
                continue
            term = term.strip()
            prefix = term.endswith("*")
            suffix = term.startswith("*")
            core = term.strip("*")
            if not core:
                continue
            key = core if cs else _lower_same_len(core)
            (cs_words if cs else ci_words).setdefault(key, []).append((kid, prefix, suffix, len(core)))
        self._ci = self._build(ci_words)
        self._cs = self._build(cs_words)
        self._ci_py = ci_words if self._ci is None else None
        self._cs_py = cs_words if self._cs is None else None

    @staticmethod
    def _build(words: dict):
        if not words or ahocorasick is None:
            return None
        a = ahocorasick.Automaton()
        for k, v in words.items():
            a.add_word(k, v)
        a.make_automaton()
        return a

    @property
    def empty(self) -> bool:
        return not (self._ci or self._cs or self._regex or self._ci_py or self._cs_py)

    def _iter_literal(self, auto, pywords, hay):
        if auto is not None:
            yield from auto.iter(hay)
        elif pywords:
            for k, v in pywords.items():
                i = hay.find(k)
                while i >= 0:
                    yield i + len(k) - 1, v
                    i = hay.find(k, i + 1)

    def scan(self, text: str) -> list[tuple[int, int, str]]:
        if not text or self.empty:
            return []
        counts: dict[int, int] = {}
        first: dict[int, tuple[int, int]] = {}
        n = len(text)

        def hit(kid, s, e):
            counts[kid] = counts.get(kid, 0) + 1
            if kid not in first:
                first[kid] = (s, e)

        for auto, pyw, hay in ((self._ci, self._ci_py, None), (self._cs, self._cs_py, text)):
            if auto is None and not pyw:
                continue
            if hay is None:
                hay = _lower_same_len(text)
            for end, entries in self._iter_literal(auto, pyw, hay):
                for kid, prefix, suffix, ln in entries:
                    start = end - ln + 1
                    if not suffix and start > 0 and _wordch(text[start - 1]) and _wordch(text[start]):
                        continue
                    if not prefix and end + 1 < n and _wordch(text[end + 1]) and _wordch(text[end]):
                        continue
                    hit(kid, start, end + 1)

        if self._regex:
            chunk = text[:REGEX_SCAN_CAP]
            for kid, rx in self._regex:
                try:
                    for m in rx.finditer(chunk):
                        if m.end() > m.start():
                            hit(kid, m.start(), m.end())
                except Exception:
                    continue

        out = []
        for kid in sorted(counts):
            s, e = first[kid]
            out.append((kid, counts[kid], _snippet(text, s, e)))
        return out
