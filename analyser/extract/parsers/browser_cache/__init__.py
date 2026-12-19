"""Browser cache readers (shared library; docs/validation/media-artifacts.md).

Public API (stable; reused by the web-artifact work):

  CachedObject                       one cache entry: url, key, status_line, headers [(name, value)], body (as
                                     stored), body_ref (external body file), sparse ranges, times (the cache's own
                                     timestamps, epoch UTC), provenance (cache file + offsets), notes;
                                     .decoded_body() -> (bytes, note)  gzip / deflate / br (optional 'brotli') / zstd
                                     .media_kind() -> picture | video | video_segment | audio | playlist | document | other
                                     .summary() -> JSON-able dict (artifact data)
  detect(head, name, path) -> str | None
                                     'chromium_simple' | 'chromium_blockfile_index' | 'chromium_block_file' |
                                     'firefox_cache2' (name + path based; confirm with parse_firefox_entry) |
                                     'safari_cachedb' (name based; confirm with the table set)
  parse_simple_entry(data, name)     Chromium Simple Cache entry file (_0 / _1 / _s)
  parse_blockfile(read_file)         Chromium blockfile cache: read_file(sibling_name) -> bytes | None
  parse_firefox_entry(data, name)    Firefox cache2 entry file
  parse_safari_cachedb(conn, read_fs_cached, name)   WebKit / CFNetwork Cache.db
  sparse_assemble(obj)               contiguous prefix of a Chromium sparse entry
  fragments.group(segments)          web-video fragment grouping and conservative concatenation

Wording rule for every consumer: an object is "present in cache"; never say a page or video was "viewed".
"""
from __future__ import annotations

import re
from typing import Optional

from . import fragments  # noqa: F401
from .chromium import index_header, is_block_file, is_blockfile_index, is_simple, parse_blockfile  # noqa: F401
from .chromium import parse_simple as parse_simple_entry  # noqa: F401
from .chromium import sparse_assemble  # noqa: F401
from .firefox import looks_like_entry_name  # noqa: F401
from .firefox import parse_entry as parse_firefox_entry  # noqa: F401
from .model import PRESENT_NOTE, CachedObject, decode_body, url_from_key  # noqa: F401
from .safari import is_cachedb  # noqa: F401
from .safari import parse_cachedb as parse_safari_cachedb  # noqa: F401

VERSION = "browser-cache-1"


def detect(head: bytes, name: str, path: Optional[str] = None) -> Optional[str]:
    base = re.split(r"[\\/]", name or "")[-1]
    low = base.lower()
    p = (path or "").replace("\\", "/").lower()
    if is_simple(head):
        return "chromium_simple"
    if low == "index" and is_blockfile_index(head):
        return "chromium_blockfile_index"
    if re.fullmatch(r"data_\d+", low) and is_block_file(head):
        return "chromium_block_file"
    if looks_like_entry_name(base) and ("/cache2/entries/" in p or not p):
        return "firefox_cache2"
    if low == "cache.db" and head[:16] == b"SQLite format 3\x00":
        return "safari_cachedb"
    return None
