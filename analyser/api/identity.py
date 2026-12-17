"""Communications identity resolution: merge the identifiers of one person (email addresses, phone numbers,
chat display names) into a single canonical participant.

Evidence used (all from the case DB, computed at query time and cached per DB version):
  * emails:   from_name <-> from_addr (and meta.to_names / meta.from_name if the extractor recorded them)
  * contacts: contact artifacts (vCard): name <-> phones <-> emails
  * chats:    a chat display name equal (after normalisation) to a known name joins that person
  * email local part "ravi.mehta@x" <-> a known name "Ravi Mehta"
Names are normalised (casefold, punctuation stripped, whitespace collapsed); phones compare on their last
9 digits so "+44 7700 900123" and "07700900123" match.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import unicodedata

_PHONE = re.compile(r"^\+?[\d\s().-]{6,}$")
_PUNCT = re.compile(r"[^\w\s]", re.U)
_lock = threading.Lock()
_cache: dict[str, tuple[tuple, "Identities"]] = {}


def norm_name(s: str | None) -> str:
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s).casefold()
    s = _PUNCT.sub(" ", s).replace("_", " ")
    return " ".join(s.split())


def key_of(ident: str | None) -> str | None:
    if not ident:
        return None
    s = str(ident).strip()
    if not s or s.lower().startswith("group") or s in ("(system)", "system", "unknown"):
        return None
    if "@" in s:
        return "e:" + s.lower().strip("<>")
    if _PHONE.match(s):
        digits = re.sub(r"\D", "", s)
        if len(digits) >= 6:
            return "p:" + digits[-9:]
    n = norm_name(s)
    return "n:" + n if len(n) >= 2 else None


def _kind(ident: str) -> int:
    k = key_of(ident) or ""
    return {"e": 0, "p": 1, "n": 2}.get(k[:1], 3)


class Identities:
    def __init__(self):
        self.parent: dict[str, str] = {}
        self.canon: dict[str, str] = {}          # raw comm identifier -> canonical id
        self.members: dict[str, set[str]] = {}   # canonical id -> raw comm identifiers
        self.aliases: dict[str, list[str]] = {}  # canonical id -> all known identifiers/names (excl. id)
        self.labels: dict[str, str] = {}
        self._key_canon: dict[str, str] = {}     # key root -> canonical id

    # union-find over keys
    def _find(self, k: str) -> str:
        p = self.parent.setdefault(k, k)
        while p != self.parent[p]:
            self.parent[p] = self.parent[self.parent[p]]
            p = self.parent[p]
        self.parent[k] = p
        return p

    def _union(self, a: str | None, b: str | None):
        if a and b:
            ra, rb = self._find(a), self._find(b)
            if ra != rb:
                self.parent[ra] = rb

    def resolve(self, ident: str) -> str:
        """Canonical id for a raw identifier, alias, name or canonical id."""
        if ident in self.canon:
            return self.canon[ident]
        if ident in self.members:
            return ident
        k = key_of(ident)
        if k and k in self.parent:
            return self._key_canon.get(self._find(k), ident)
        return ident

    def raw_members(self, ident: str) -> list[str]:
        c = self.resolve(ident)
        return sorted(self.members.get(c, {ident}))


def build(con: sqlite3.Connection) -> Identities:
    idt = Identities()
    raw_counts = {r[0]: r[1] for r in con.execute(
        "SELECT x, COUNT(*) FROM (SELECT sender x FROM comms UNION ALL SELECT recipient FROM comms) GROUP BY x")}
    names: dict[str, dict[str, int]] = {}   # key root later; collect display names per key
    all_idents: dict[str, set[str]] = {}

    def note(k: str | None, display: str | None, weight: int = 1):
        if k and display:
            names.setdefault(k, {})
            names[k][display] = names[k].get(display, 0) + weight

    def seen(k: str | None, raw: str):
        if k:
            idt._find(k)
            all_idents.setdefault(k, set()).add(raw)

    for raw, n in raw_counts.items():
        k = key_of(raw)
        seen(k, raw)
        if k and k.startswith("n:"):
            note(k, raw, n)
    for addr, name, n in con.execute("SELECT from_addr, from_name, COUNT(*) FROM emails WHERE from_addr IS NOT NULL "
                                     "AND from_addr <> '' GROUP BY 1, 2"):
        ka = key_of(addr)
        seen(ka, addr)
        if name and "@" not in name:
            kn = key_of(name)
            seen(kn, name)
            idt._union(ka, kn)
            note(kn, name, n)
    for (meta,) in con.execute("SELECT i.meta FROM items i JOIN emails e ON e.item_id = i.id "
                               "WHERE i.meta LIKE '%to_names%'"):
        try:
            for pair in (json.loads(meta) or {}).get("to_names") or []:
                nm, addr = (pair[0], pair[1]) if isinstance(pair, (list, tuple)) else (pair.get("name"), pair.get("addr"))
                if nm and addr and "@" not in nm:
                    seen(key_of(addr), addr)
                    seen(key_of(nm), nm)
                    idt._union(key_of(addr), key_of(nm))
                    note(key_of(nm), nm)
        except (ValueError, TypeError, IndexError, AttributeError):
            pass
    for (data,) in con.execute("SELECT data FROM artifacts WHERE type = 'contact'"):
        try:
            d = json.loads(data) or {}
        except (ValueError, TypeError):
            continue
        keys = []
        nm = d.get("name")
        if nm:
            keys.append(key_of(nm))
            seen(key_of(nm), nm)
            note(key_of(nm), nm, 2)
        for v in list(d.get("phones") or []) + list(d.get("emails") or []):
            keys.append(key_of(v))
            seen(key_of(v), v)
        keys = [k for k in keys if k]
        for k in keys[1:]:
            idt._union(keys[0], k)
    # email local part "ravi.mehta" / "ravi_mehta" <-> known name "Ravi Mehta"
    name_keys = {k for k in idt.parent if k.startswith("n:") and " " in k}
    for k in list(idt.parent):
        if k.startswith("e:"):
            local = "n:" + norm_name(re.sub(r"[._-]+", " ", k[2:].split("@")[0]))
            if local in name_keys:
                idt._union(k, local)

    # groups
    groups: dict[str, list[str]] = {}
    for k in idt.parent:
        groups.setdefault(idt._find(k), []).append(k)
    for root, keys in groups.items():
        raws = sorted({r for k in keys for r in all_idents.get(k, ()) if r in raw_counts})
        idents = {r for k in keys for r in all_idents.get(k, ())}
        if not raws:
            continue
        cid = sorted(raws, key=lambda r: (_kind(r), -raw_counts.get(r, 0), r))[0]
        disp: dict[str, int] = {}
        for k in keys:
            for nm, n in names.get(k, {}).items():
                disp[nm] = disp.get(nm, 0) + n
        label = sorted(disp, key=lambda nm: (-disp[nm], -len(nm), nm))[0] if disp else cid
        idt._key_canon[root] = cid
        idt.labels[cid] = label
        idt.members[cid] = set(raws)
        idt.aliases[cid] = sorted(idents - {cid}, key=str.lower)
        for r in raws:
            idt.canon[r] = cid
    for raw in raw_counts:  # identifiers with no key (group chats, system)
        if raw not in idt.canon:
            idt.canon[raw] = raw
            idt.members[raw] = {raw}
            idt.aliases[raw] = []
            idt.labels[raw] = raw
    return idt


def _version(db_file: str) -> tuple:
    out = []
    for suffix in ("", "-wal"):
        try:
            st = os.stat(db_file + suffix)
            out += [st.st_mtime_ns, st.st_size]
        except OSError:
            out += [0, 0]
    return tuple(out)


def identities(con: sqlite3.Connection) -> Identities:
    db_file = con.execute("PRAGMA database_list").fetchone()[2] or ""
    ver = _version(db_file) if db_file else None
    with _lock:
        hit = _cache.get(db_file)
        if hit and ver is not None and hit[0] == ver:
            return hit[1]
    idt = build(con)
    if db_file:
        with _lock:
            _cache[db_file] = (ver, idt)
    return idt
