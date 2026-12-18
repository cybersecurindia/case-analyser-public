"""Small path languages for custom artifacts.

JSON path (dotted / array syntax, a safe subset of JSONPath):
    $                      the document itself (also the empty path)
    messages               key 'messages'
    data.items[*]          every element of the array data.items
    conversations[*].messages[*]   flattened: every message of every conversation
    [*]                    every element of a top-level array
    *                      every value of an object (or element of an array)
    list[0] / list[-1]     one element
    ["key.with.dots"]      a key that contains dots or spaces
Field paths are evaluated relative to the record and take the FIRST match. ``^`` steps to the parent record
(e.g. ``^.title`` = the title of the conversation a message belongs to), available only for records selected by
a path.

XML: ElementTree's XPath subset (``.//sms``, ``thread/message[@type='1']``); field sources are ``@attr``,
``child``, ``child/@attr``, ``.`` (element text) or ``text()``.
"""
from __future__ import annotations

import re
from typing import Any, Iterator

_TOKEN = re.compile(r"""\s*(?:
      \[\s*\*\s*\]                       (?P<all>)
    | \[\s*(?P<idx>-?\d+)\s*\]
    | \[\s*(?P<q>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*\]
    | (?P<star>\*)
    | (?P<up>\^)
    | (?P<key>[^.\[\]]+)
    )\s*\.?""", re.X)


class PathError(ValueError):
    pass


def compile_path(path: str) -> list[tuple]:
    p = (path or "").strip()
    if p.startswith("$"):
        p = p[1:]
        if p.startswith("."):
            p = p[1:]
    toks: list[tuple] = []
    pos = 0
    while pos < len(p):
        m = _TOKEN.match(p, pos)
        if not m or m.end() == pos:
            raise PathError(f"Invalid path {path!r} near position {pos}")
        if m.group("all") is not None:
            toks.append(("all",))
        elif m.group("idx") is not None:
            toks.append(("idx", int(m.group("idx"))))
        elif m.group("q") is not None:
            raw = m.group("q")[1:-1]
            toks.append(("key", re.sub(r"\\(.)", r"\1", raw)))
        elif m.group("star") is not None:
            toks.append(("all",))
        elif m.group("up") is not None:
            toks.append(("up",))
        else:
            toks.append(("key", m.group("key").strip()))
        pos = m.end()
    return toks


def select(doc: Any, path: str, limit: int = 1_000_000) -> Iterator[tuple[Any, list]]:
    """Yield (record, parents) for every value the path selects; parents[-1] is the nearest container record."""
    toks = compile_path(path)
    if any(t[0] == "up" for t in toks):
        raise PathError("'^' (parent) is only allowed in field paths")
    n = 0

    def walk(v, i, parents):
        nonlocal n
        if n >= limit:
            return
        if i == len(toks):
            n += 1
            yield v, parents
            return
        t = toks[i]
        if t[0] == "key":
            if isinstance(v, dict) and t[1] in v:
                yield from walk(v[t[1]], i + 1, parents + [v])
        elif t[0] == "idx":
            if isinstance(v, list) and -len(v) <= t[1] < len(v):
                yield from walk(v[t[1]], i + 1, parents + [v])
        else:
            if isinstance(v, list):
                for x in v:
                    yield from walk(x, i + 1, parents + [v])
            elif isinstance(v, dict):
                for x in v.values():
                    yield from walk(x, i + 1, parents + [v])
    yield from walk(doc, 0, [])


def get(record: Any, path: str, parents: list | None = None):
    """First value at a field path relative to record (None if absent)."""
    toks = compile_path(path)
    v = record
    chain = list(parents or [])
    for t in toks:
        if t[0] == "up":
            # skip list containers: '^' means the enclosing OBJECT
            while chain and not isinstance(chain[-1], dict):
                chain.pop()
            if not chain:
                return None
            v = chain.pop()
            continue
        if t[0] == "key":
            if not isinstance(v, dict) or t[1] not in v:
                return None
            v = v[t[1]]
        elif t[0] == "idx":
            if not isinstance(v, list) or not (-len(v) <= t[1] < len(v)):
                return None
            v = v[t[1]]
        else:
            if isinstance(v, list):
                v = v[0] if v else None
            elif isinstance(v, dict):
                v = next(iter(v.values()), None)
            else:
                return None
    return v


def xml_get(el, src: str):
    """Value of an XML field source relative to element el."""
    s = (src or ".").strip()
    if s in (".", "text()"):
        return (el.text or "").strip() or None
    if s.startswith("@"):
        return _attr(el, s[1:])
    if "/@" in s:
        p, a = s.rsplit("/@", 1)
        c = el.find(p)
        return _attr(c, a) if c is not None else None
    if s.endswith("/text()"):
        s = s[:-7]
    c = el.find(s)
    if c is None:
        return None
    return "".join(c.itertext()).strip() or None


def _attr(el, name: str):
    v = el.get(name)
    if v is None:          # namespaced attribute: match local name
        for k, x in el.attrib.items():
            if k.rsplit("}", 1)[-1] == name:
                return x
    return v
