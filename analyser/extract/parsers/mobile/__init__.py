"""Mobile app decoders (Android / iOS app databases and files from full file-system extractions).

Registry shared by the android/ and ios/ packages. Each decoder module registers itself with ``@decoder(...)`` and
is imported lazily by ``load_all()``. Dispatch happens from analyse._sqlite (SQLite) and analyse() (plist / XML /
protobuf / SEGB / other files) through ``run_sqlite`` and ``run_file``.

A decoder is matched by STRUCTURE first (table + column signature, magic bytes) and by path only as a hint, because
extractions rename/relocate files. ``ctx`` carries what is known about the item: ``name`` (file name as indexed),
``path`` (logical path inside the evidence, when the ingest supplies it, else None), ``sidecars`` (callable
``sidecars(suffix) -> opener|None`` for -wal / -journal / -shm siblings, when supplied) and ``passwords`` (case
password list, for app-level decryption).

Return value of a decoder: ``(artifacts, comms, meta)`` exactly as parsers/chats.parse_phone_db, or None.
Every artifact locator starts with ``mobile:<platform>:<app>:`` and every data dict carries ``app`` and ``platform``.
"""
from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass, field
from typing import Callable, Optional

_SQLITE: list = []   # (name, platform, match(tables:set, conn, ctx)->bool, parse(conn, tables, limit, ctx))
_FILE: list = []     # (name, platform, match(head:bytes, ctx)->bool, parse(opener, size, limit, ctx))
_LOADED = False


@dataclass
class Ctx:
    name: str = ""
    path: Optional[str] = None
    sidecars: Optional[Callable] = None
    passwords: list = field(default_factory=list)
    apps: Optional[set] = None    # selective decoding: None = all, else set of decoder names allowed


def sqlite_decoder(name: str, platform: str, match: Callable):
    def wrap(fn):
        _SQLITE.append((name, platform, match, fn))
        return fn
    return wrap


def file_decoder(name: str, platform: str, match: Callable):
    def wrap(fn):
        _FILE.append((name, platform, match, fn))
        return fn
    return wrap


def load_all() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    for sub in ("android", "ios"):
        pkg = importlib.import_module(f"{__name__}.{sub}")
        for m in pkgutil.iter_modules(pkg.__path__):
            if not m.name.startswith("_"):
                importlib.import_module(f"{pkg.__name__}.{m.name}")


def decoders() -> list[dict]:
    load_all()
    return [{"name": n, "platform": p, "kind": "sqlite"} for n, p, _, _ in _SQLITE] + \
           [{"name": n, "platform": p, "kind": "file"} for n, p, _, _ in _FILE]


def run_sqlite(conn, tables: set, limit: int, ctx: Optional[Ctx] = None):
    load_all()
    ctx = ctx or Ctx()
    for n, p, match, fn in _SQLITE:
        if ctx.apps is not None and n not in ctx.apps:
            continue
        try:
            if match(tables, conn, ctx):
                r = fn(conn, tables, limit, ctx)
                if r:
                    r[2].setdefault("app", n)
                    r[2].setdefault("decoder", f"mobile:{p}:{n}")
                    return r
        except Exception as e:  # noqa: BLE001 - a decoder must never kill analysis
            return [], [], {"app": n, "decoder_error": f"{type(e).__name__}: {str(e)[:200]}"}
    return None


def run_file(opener, head: bytes, size: int, limit: int, ctx: Optional[Ctx] = None):
    load_all()
    ctx = ctx or Ctx()
    for n, p, match, fn in _FILE:
        if ctx.apps is not None and n not in ctx.apps:
            continue
        try:
            if match(head, ctx):
                r = fn(opener, size, limit, ctx)
                if r:
                    r[2].setdefault("app", n)
                    r[2].setdefault("decoder", f"mobile:{p}:{n}")
                    return r
        except Exception as e:  # noqa: BLE001
            return [], [], {"app": n, "decoder_error": f"{type(e).__name__}: {str(e)[:200]}"}
    return None


def has_file_decoders(apps=None) -> bool:
    """True when at least one file-level decoder is registered (and allowed by ``apps``): analyse() skips reading
    the head of every file when there is nothing to match against."""
    load_all()
    if apps is None:
        return bool(_FILE)
    allowed = set(apps)
    return any(n in allowed for n, _, _, _ in _FILE)
