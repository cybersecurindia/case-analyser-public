"""macOS OS artifact parsers (dispatched by analyser/extract/parsers/os_dispatch.py).

Modules:
  unifiedlog  Unified Logs: native *.tracev3 (structural reader: header / catalog / LZ4 chunksets / firehose /
              simpledump / statedump / oversize; format strings from uuidtext / dsc are NOT resolved) and exports of
              ``log show`` (--style json / ndjson / default text) - fully parsed
  fsevents    /.fseventsd pages (gzip; record versions 1SLD / 2SLD / 3SLD)
  plists      LaunchAgents / LaunchDaemons, login items (.btm background items, com.apple.loginitems.plist),
              recent items (*.sfl / *.sfl2 / *.sfl3 NSKeyedArchiver shared file lists)
  dbs         QuarantineEventsV2, TCC.db, Notification Center db
Already covered elsewhere and verified by tests: KnowledgeC / interactionC, Safari History.db, Messages chat.db
(structure-matched SQLite decoders shared with iOS), shell history and SSH (parsers/linux). Spotlight
(.Spotlight-V100 store.db) is not parsed (proprietary format; see docs/validation/os-artifacts.md).
Locators start with ``mac:``.
"""
from __future__ import annotations

from .. import art as _art


def art(type_: str, ts, title: str, data: dict, locator: str, source: str) -> dict:
    from ..os_common import ok_ts
    data = {"source": source, "platform": "macos", **{k: v for k, v in data.items() if v not in (None, "", [], {})}}
    return _art(type_, ok_ts(ts) if ts is not None else None, title, data, "mac:" + locator)
