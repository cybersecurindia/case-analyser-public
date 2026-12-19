"""Shared helpers for the document-format family modules (analyser/extract/formats/*).

Every family extractor returns a plain dict:
  {text, meta, doc_time?, status?, status_detail?}
where meta always carries
  support_level: 'full' | 'text' | 'partial' | 'detected'
  support_note:  one sentence for the examiner explaining what was (not) extracted
so that no document is ever silently skipped.
"""
from __future__ import annotations

import html as _html
import re
import struct
from typing import Optional

LEVELS = ("full", "text", "partial", "detected")

# ASCII runs and UTF-16LE runs (Latin + Devanagari/Bengali/... BMP letters) of >= 4 characters
_ASCII_RUN = re.compile(rb"[\x20-\x7e\t]{4,}")
_U16_RUN = re.compile(rb"(?:[\x20-\x7e\t\xa0-\xff]\x00|[\x00-\xff][\x04\x09\x0a\x0b\x0c\x0d]|[\x10-\x27]\x20){4,}")
_TOKEN = re.compile(r"[^\s.,;:!?()\[\]{}\"'/\\|<>=+*&^%$#@~`_-]+")
_WORDLIKE = re.compile(r"(?:[A-Z]?[a-z]{2,}|[A-Z]{2,}[a-z]{0,2}|\d+(?:[a-z]{1,3})?|[A-Za-z]\d{0,3}|"
                       r"[\u00c0-\u024f\u0400-\u04ff\u0900-\u0dff\u200c\u200d]+|[A-Za-z]*[\u00c0-\u017f][a-z]+)")


_VOWEL = re.compile(r"[aeiouyAEIOUY]")


def _noise(s: str) -> bool:
    """True for typical binary noise: tokens are not word-shaped (random case/symbol mixes, no vowels)."""
    t = s.strip()
    if len(t) < 4:
        return True
    nonspace = sum(1 for ch in t if not ch.isspace())
    good = longest = 0
    toks = _TOKEN.findall(t)
    for tok in toks:
        if _WORDLIKE.fullmatch(tok) and (not tok.isascii() or not tok.isalpha() or len(tok) <= 3
                                         or _VOWEL.search(tok)):
            good += len(tok)
            if tok.isalpha() and (len(tok) >= 4 or not tok.isascii()):
                longest = max(longest, len(tok))
    if not longest or len(t) < 6:
        return True
    punct = sum(1 for ch in t if ch in ".,-:'()/")
    if good < 3 or good + 0.5 * punct < 0.8 * nonspace:
        return True
    if len(toks) == 1 and len(t) < 6:
        return True
    if len(set(t)) <= 2:
        return True
    if re.fullmatch(r"[A-Za-z0-9+/=]{40,}", t) or re.fullmatch(r"[0-9A-Fa-f]{16,}", t):
        return True
    return False


def _trim(s: str) -> tuple[str, int]:
    """(clean string, offset) - the run itself, or the run with up to 4 random bytes glued at either end removed."""
    if not _noise(s):
        return s, 0
    if len(s) < 10:
        return "", 0
    best, off = "", 0
    for a in range(0, 5):
        for z in range(0, 5):
            t = s[a:len(s) - z]
            if len(t) > len(best) and len(t) >= 6 and not _noise(t):
                best, off = t, a
    return best.strip(), off


def robust_strings(b: bytes, min_len: int = 4, limit: int = 2_000_000) -> str:
    """Printable ASCII/Latin-1 runs and UTF-16LE runs (incl. Indic, CJK, Cyrillic), de-noised and de-duplicated,
    in file order. Used for every format we can only partially decode so its content stays searchable."""
    if not b:
        return ""
    found: list[tuple[int, str]] = []
    for m in _U16_RUN.finditer(b):
        raw = m.group()
        s = raw.decode("utf-16-le", "ignore")
        s = "".join(ch for ch in s if ch.isprintable() or ch in "\t")
        if len(s) >= min_len:
            t, k = _trim(s)
            if t:
                found.append((m.start() + 2 * k, t))
    for m in _ASCII_RUN.finditer(b):
        raw = m.group()
        s = raw.decode("ascii", "replace")
        if len(s) < min_len:
            continue
        t, k = _trim(s)
        if t:
            found.append((m.start() + k, t))
    found.sort()
    out, seen, total = [], set(), 0
    for _pos, s in found:
        s = re.sub(r"\s+", " ", s).strip()
        if s in seen:
            continue
        seen.add(s)
        out.append(s)
        total += len(s) + 1
        if total >= limit:
            break
    return "\n".join(out)


_U16_LATIN_RUN = re.compile(rb"(?:[\x20-\x7e\t\xa0-\xff]\x00){4,}")


def all_strings(b: bytes, min_len: int = 4, limit: int = 2_000_000) -> str:
    """Every printable ASCII run and UTF-16LE (Latin) run of >= min_len characters, in file order, NOT de-noised -
    the equivalent of `strings -a` + `strings -el`, so a literal keyword present in an unidentified binary file is
    always in the index (the way X-Ways / EnCase / FTK index unknown file types). Non-Latin UTF-16 runs (Indic,
    CJK, Cyrillic) are added only when they pass the de-noiser, because their byte pattern also matches random
    data. Output is capped at `limit` characters (deterministic: same bytes -> same text)."""
    if not b:
        return ""
    found: list[tuple[int, str]] = []
    for m in _ASCII_RUN.finditer(b):
        if m.end() - m.start() >= min_len:
            found.append((m.start(), m.group().decode("ascii")))
    latin_spans = []
    for m in _U16_LATIN_RUN.finditer(b):
        s = m.group().decode("utf-16-le", "ignore")
        if len(s) >= min_len:
            found.append((m.start(), s))
            latin_spans.append((m.start(), m.end()))
    for m in _U16_RUN.finditer(b):
        if any(a <= m.start() and m.end() <= z for a, z in latin_spans):
            continue
        s = m.group().decode("utf-16-le", "ignore")
        s = "".join(ch for ch in s if ch.isprintable() or ch == "\t")
        if s.isascii() or len(s) < min_len:
            continue
        t, k = _trim(s)
        if t:
            found.append((m.start() + 2 * k, t))
    found.sort()
    out, total = [], 0
    for _pos, s in found:
        s = re.sub(r"\s+", " ", s).strip()
        if len(s) < min_len:
            continue
        if total + len(s) + 1 > limit:
            break
        out.append(s)
        total += len(s) + 1
    return "\n".join(out)


def result(text: str = "", level: str = "full", note: str = "", meta: Optional[dict] = None, **kw) -> dict:
    m = dict(meta or {})
    m.setdefault("support_level", level)
    if note:
        m.setdefault("support_note", note)
    r = {"text": text or "", "meta": m}
    r.update(kw)
    return r


def ole_strings_text(ole, skip_prefix=("\x05",), max_bytes: int = 32 * 1024 * 1024, only: Optional[list] = None) -> str:
    """Robust strings over every stream of an OLE compound file (or only the given stream paths)."""
    parts, used = [], 0
    paths = only if only is not None else ole.listdir(streams=True, storages=False)
    for path in paths:
        if isinstance(path, str):
            path = path.split("/")
        if path and path[-1].startswith(skip_prefix):
            continue
        try:
            data = ole.openstream(path).read(max(0, max_bytes - used))
        except Exception:  # noqa: BLE001
            continue
        used += len(data)
        s = robust_strings(data)
        if s:
            parts.append(s)
        if used >= max_bytes:
            break
    return "\n".join(parts)


def ole_meta(ole) -> tuple[dict, Optional[float]]:
    from ..textutil import iso, to_epoch
    meta: dict = {}
    created = None
    try:
        m = ole.get_metadata()
        for attr, key in (("title", "title"), ("subject", "subject"), ("author", "author"),
                          ("last_saved_by", "last_modified_by"), ("company", "company"),
                          ("creating_application", "application"), ("keywords", "keywords"),
                          ("comments", "comments"), ("manager", "manager"), ("category", "category"),
                          ("template", "template")):
            v = getattr(m, attr, None)
            if v:
                meta[key] = v.decode("cp1252", "replace") if isinstance(v, bytes) else str(v)
        if m.create_time:
            created = to_epoch(m.create_time)
            if created:
                meta["created"] = iso(created)
        if m.last_saved_time:
            t = to_epoch(m.last_saved_time)
            if t:
                meta["modified"] = iso(t)
        if m.last_printed:
            t = to_epoch(m.last_printed)
            if t:
                meta["last_printed"] = iso(t)
        for attr, key in (("num_pages", "pages"), ("num_words", "words"), ("num_chars", "chars"),
                          ("revision_number", "revision"), ("slides", "slides"), ("notes", "notes_count")):
            v = getattr(m, attr, None)
            if v:
                meta[key] = v.decode("cp1252", "replace") if isinstance(v, bytes) else v
        te = getattr(m, "total_edit_time", None)    # PIDSI_EDITTIME: 100 ns units (document-artifacts)
        if isinstance(te, int) and 0 < te < 10 ** 17:
            meta["total_edit_time_minutes"] = round(te / 1e7 / 60)
        sec = getattr(m, "security", None)
        if isinstance(sec, int) and sec:
            meta["doc_security"] = sec
    except Exception:  # noqa: BLE001
        pass
    return meta, created


def paras_html(text: str) -> str:
    """Plain text -> paragraphs (<p>) keeping line breaks; tab-separated runs become table rows."""
    blocks = re.split(r"\n\s*\n", text or "")
    out = []
    for b in blocks:
        b = b.strip("\n")
        if not b.strip():
            continue
        lines = b.split("\n")
        if len(lines) >= 1 and all("\t" in ln for ln in lines) and len(lines) >= 2:
            rows = "".join("<tr>" + "".join(f"<td>{_html.escape(c)}</td>" for c in ln.split("\t")) + "</tr>"
                           for ln in lines)
            out.append(f"<table>{rows}</table>")
        else:
            out.append("<p>" + "<br>".join(_html.escape(ln) for ln in lines) + "</p>")
    return "".join(out)


def u16(b: bytes, o: int) -> int:
    return struct.unpack_from("<H", b, o)[0]


def u32(b: bytes, o: int) -> int:
    return struct.unpack_from("<I", b, o)[0]


def i32(b: bytes, o: int) -> int:
    return struct.unpack_from("<i", b, o)[0]


def strip_tags(x: str) -> str:
    x = re.sub(r"<!--.*?-->", " ", x, flags=re.S)
    x = re.sub(r"<(script|style)\b.*?</\1\s*>", " ", x, flags=re.S | re.I)
    x = re.sub(r"<br\s*/?>|</p>|</div>|</h\d>|</li>|</tr>", "\n", x, flags=re.I)
    x = re.sub(r"<[^>]*>", " ", x)
    return _html.unescape(x)


def safe_xml(data: bytes):
    """ElementTree parse that refuses DTD entity declarations (billion-laughs / XXE)."""
    import xml.etree.ElementTree as ET
    head = data[:4096]
    if b"<!ENTITY" in head or b"<!ENTITY" in data[:200000]:
        data = re.sub(rb"<!DOCTYPE[^\[>]*(\[.*?\])?\s*>", b"", data, count=1, flags=re.S)
    return ET.fromstring(data)


def local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag
