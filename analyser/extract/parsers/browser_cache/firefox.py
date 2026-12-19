"""Firefox / Gecko cache2 entry files (``cache2/entries/<40 hex SHA-1 of the key>``).

Layout (netwerk/cache2/CacheFileMetadata): [body][metadata][uint32 BE offset of metadata].
Metadata: uint32 hash of the metadata, uint16 hash per 256 KiB body chunk, then CacheFileMetadataHeader
(all big-endian uint32: version, fetch_count, last_fetched, last_modified, frecency, expiration_time, key_size and,
from version 2, flags), the key + NUL, then NUL-separated element name/value pairs ('response-head',
'request-method', 'original-response-headers', 'net-response-time-onstart' ...). Times are unix seconds.
The cache2 ``index`` file is not needed: each entry describes itself.
"""
from __future__ import annotations

import re
import struct
from typing import Optional

from .model import CachedObject, ok_ts, parse_header_block, url_from_key

CHUNK = 256 * 1024
NAME_RX = re.compile(r"^[0-9A-F]{40}$")


def looks_like_entry_name(name: str) -> bool:
    return bool(NAME_RX.match(name or ""))


def metadata_offset(tail4: bytes, size: int) -> Optional[int]:
    if len(tail4) != 4:
        return None
    off = struct.unpack(">I", tail4)[0]
    return off if 0 <= off < size - 4 else None


def parse_entry(data: bytes, name: str = "") -> Optional[CachedObject]:
    if len(data) < 4 + 4 + 32:
        return None
    off = metadata_offset(data[-4:], len(data))
    if off is None:
        return None
    nchunks = (off + CHUNK - 1) // CHUNK
    p = off + 4 + 2 * nchunks
    if p + 28 > len(data) - 4:
        return None
    version, fetch_count, last_fetched, last_modified, frecency, expiration, key_size = struct.unpack_from(">7I", data, p)
    if version not in (1, 2, 3) or key_size == 0 or key_size > 64 * 1024:
        return None
    hdr = 32 if version >= 2 else 28
    flags = struct.unpack_from(">I", data, p + 28)[0] if version >= 2 else 0
    kstart = p + hdr
    key = data[kstart:kstart + key_size].decode("utf-8", "replace")
    if kstart + key_size >= len(data) or data[kstart + key_size:kstart + key_size + 1] != b"\x00":
        return None
    elems_raw = data[kstart + key_size + 1:len(data) - 4]
    parts = elems_raw.split(b"\x00")
    elems: dict = {}
    for i in range(0, len(parts) - 1, 2):
        k = parts[i].decode("utf-8", "replace")
        if not k:
            break
        elems[k] = parts[i + 1].decode("utf-8", "replace")
    obj = CachedObject("firefox_cache2", key, url_from_key(key))
    obj.times = {"last_fetched": ok_ts(last_fetched), "last_modified_in_cache": ok_ts(last_modified),
                 "expires": ok_ts(expiration) if expiration != 0xFFFFFFFF else None}
    for k in ("net-response-time-onstart", "net-response-time-onstop"):
        if k in elems:
            obj.provenance[k] = elems[k]
    status, headers = parse_header_block(elems.get("response-head") or "")
    obj.status_line, obj.headers = status, headers
    obj.body = data[:off]
    obj.body_size = off
    obj.provenance.update({"file": name or None, "body_offset": 0, "body_length": off, "metadata_offset": off,
                           "metadata_version": version, "fetch_count": fetch_count, "frecency": frecency,
                           "flags": flags, "request_method": elems.get("request-method")})
    if "alt-data" in elems:
        obj.notes.append("entry holds alternative data (e.g. compiled script) after the body")
        m = re.match(r"^(\d+);", elems["alt-data"])
        if m and int(m.group(1)) <= off:
            obj.body = data[:int(m.group(1))]
            obj.body_size = int(m.group(1))
            obj.provenance["body_length"] = obj.body_size
    return obj
