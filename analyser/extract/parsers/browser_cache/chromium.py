"""Chromium disk cache (Chrome, Edge, Brave, Opera, Electron apps, Android WebView).

Simple Cache (default on Android / Linux / macOS and newer Windows builds), one file per entry, ``<16 hex>_0``:
    SimpleFileHeader   uint64 magic 0xfcfb6d1ba7725c30, uint32 version, uint32 key_length, uint32 key_hash
                       (24 bytes with alignment), then the key
    stream 1 (body)    followed by SimpleFileEOF (uint64 magic 0xf4fa6f45970d41d8, uint32 flags, uint32 crc,
                       uint32 stream_size; 24 bytes)
    stream 0 (HTTP response info, a base::Pickle), optional SHA-256 of the key (flag 2), SimpleFileEOF
  ``<16 hex>_s`` sparse files (media range requests): header + key, then ranges
    (uint64 magic 0xeb97bf016553676b, int64 offset, int64 length, uint32 crc, padding) + data.

Blockfile cache (older Windows Chrome / Edge, ``index`` + ``data_0..3`` + ``f_XXXXXX``):
    index        IndexHeader (magic 0xC103CAC3) + hash table of CacheAddr
    data_N       BlockFileHeader (magic 0xC104CAC3, 8192 bytes) + fixed-size blocks; data_1 holds EntryStore
                 records (256-byte blocks), data_2/3 hold small streams, larger streams live in f_XXXXXX files.
    CacheAddr    bit 31 initialised; bits 28-30 file type (0 external f_, 1 rankings, 2 256 B, 3 1 KiB, 4 4 KiB);
                 bits 24-25 block count - 1; bits 16-23 data_N file number; bits 0-15 first block.

Stream 0 of both caches is the pickled HttpResponseInfo: uint32 payload size, int32 flags, int64 request_time,
int64 response_time, then the raw headers (NUL separated) as a length-prefixed string.
"""
from __future__ import annotations

import struct
from typing import Callable, Iterator, Optional

from .model import CachedObject, parse_header_block, url_from_key, webkit_time

SIMPLE_MAGIC = 0xFCFB6D1BA7725C30
SIMPLE_EOF_MAGIC = 0xF4FA6F45970D41D8
SPARSE_MAGIC = 0xEB97BF016553676B
SIMPLE_HEADER = 24
SIMPLE_EOF = 24
FLAG_HAS_CRC = 1
FLAG_HAS_KEY_SHA256 = 2
INDEX_MAGIC = 0xC103CAC3
BLOCK_MAGIC = 0xC104CAC3
BLOCK_HEADER = 8192
BLOCK_SIZES = {1: 36, 2: 256, 3: 1024, 4: 4096, 6: 104, 7: 48}
MAX_ENTRIES = 500_000


def is_simple(head: bytes) -> bool:
    return len(head) >= 8 and struct.unpack_from("<Q", head)[0] == SIMPLE_MAGIC


def is_blockfile_index(head: bytes) -> bool:
    return len(head) >= 8 and struct.unpack_from("<I", head)[0] == INDEX_MAGIC


def is_block_file(head: bytes) -> bool:
    return len(head) >= 8 and struct.unpack_from("<I", head)[0] == BLOCK_MAGIC


# ============================================================================================ response info pickle
def parse_response_info(blob: bytes, obj: CachedObject) -> None:
    """Fill status line, headers and request/response times from a pickled HttpResponseInfo (tolerant)."""
    if len(blob) < 24:
        return
    try:
        flags, req, resp = struct.unpack_from("<iqq", blob, 4)
        obj.times["request_time"] = webkit_time(req)
        obj.times["response_time"] = webkit_time(resp)
        obj.provenance["response_info_flags"] = flags
    except struct.error:
        pass
    i = blob.find(b"HTTP/")
    if i < 0:
        return
    j = blob.find(b"\x00\x00", i)
    raw = blob[i:j if j > 0 else len(blob)]
    status, headers = parse_header_block(raw.decode("latin-1", "replace"))
    obj.status_line, obj.headers = status, headers


# ============================================================================================ Simple cache
def parse_simple(data: bytes, name: str = "") -> Optional[CachedObject]:
    """One Simple Cache entry file (_0, _1 or _s). Returns None when the file is not an entry."""
    if not is_simple(data) or len(data) < SIMPLE_HEADER:
        return None
    version, key_len, key_hash = struct.unpack_from("<III", data, 8)
    if key_len > 1_000_000 or SIMPLE_HEADER + key_len > len(data):
        return None
    key = data[SIMPLE_HEADER:SIMPLE_HEADER + key_len].decode("utf-8", "replace")
    if name.lower().endswith("_s"):
        return _parse_sparse(data, name, key, version)
    obj = CachedObject("chromium_simple", key, url_from_key(key))
    obj.provenance = {"file": name or None, "format_version": version, "key_hash": f"{key_hash:08x}"}
    # stream 0 EOF at the very end
    if len(data) < SIMPLE_HEADER + key_len + 2 * SIMPLE_EOF:
        obj.notes.append("entry truncated (no end-of-stream records)")
        return obj
    m0, flags0, _crc0, size0 = struct.unpack_from("<QIII", data, len(data) - SIMPLE_EOF)
    if m0 != SIMPLE_EOF_MAGIC:
        obj.notes.append("end-of-stream record of stream 0 not found (damaged or stream-2 file)")
        return obj
    sha = 32 if flags0 & FLAG_HAS_KEY_SHA256 else 0
    s0_end = len(data) - SIMPLE_EOF - sha
    s0_start = s0_end - size0
    if s0_start < SIMPLE_HEADER + key_len + SIMPLE_EOF:
        obj.notes.append("stream 0 size inconsistent")
        return obj
    parse_response_info(data[s0_start:s0_end], obj)
    eof1 = s0_start - SIMPLE_EOF
    m1, _f1, _c1, size1 = struct.unpack_from("<QIII", data, eof1)
    body_start = SIMPLE_HEADER + key_len
    if m1 != SIMPLE_EOF_MAGIC or body_start + size1 != eof1:
        # stream-1 EOF missing: the body is what lies between key and stream 0 EOF
        size1 = max(0, eof1 - body_start)
        obj.notes.append("stream 1 end record inconsistent; body taken as the bytes before stream 0")
    obj.body = data[body_start:body_start + size1]
    obj.body_size = size1
    obj.provenance.update({"body_offset": body_start, "body_length": size1, "headers_offset": s0_start,
                           "headers_length": size0})
    return obj


def _parse_sparse(data: bytes, name: str, key: str, version: int) -> CachedObject:
    obj = CachedObject("chromium_sparse", key, url_from_key(key))
    obj.provenance = {"file": name or None, "format_version": version, "ranges_at": []}
    pos = SIMPLE_HEADER + len(key.encode("utf-8", "replace"))
    # the key length in bytes is what was stored; recompute from the header to be exact
    pos = SIMPLE_HEADER + struct.unpack_from("<I", data, 12)[0]
    n = 0
    while pos + 28 <= len(data) and n < 100_000:
        magic, off, length = struct.unpack_from("<Qqq", data, pos)
        if magic != SPARSE_MAGIC or length < 0 or off < 0:
            break
        hdr = 32   # SparseRangeHeader: magic, offset, length, crc (4) + padding -> 32 bytes
        start = pos + hdr
        chunk = data[start:start + length]
        obj.sparse.append((off, chunk))
        obj.provenance["ranges_at"].append([start, len(chunk)])
        pos = start + length
        n += 1
    obj.provenance["ranges_at"] = obj.provenance["ranges_at"][:200]
    obj.body_size = sum(len(c) for _, c in obj.sparse)
    obj.notes.append("sparse entry: byte ranges of a resource fetched with HTTP range requests (typically media)")
    return obj


def sparse_assemble(obj: CachedObject) -> tuple[bytes, list]:
    """Concatenate contiguous sparse ranges from offset 0; returns (bytes, gaps[[from, to]])."""
    out = bytearray()
    gaps = []
    for off, chunk in sorted(obj.sparse, key=lambda x: x[0]):
        if off > len(out):
            gaps.append([len(out), off])
            break   # only the contiguous prefix is assembled
        if off + len(chunk) > len(out):
            out += chunk[len(out) - off:]
    return bytes(out), gaps


# ============================================================================================ blockfile cache
def _addr(a: int) -> Optional[dict]:
    if not a & 0x80000000:
        return None
    ftype = (a >> 28) & 7
    if ftype == 0:
        return {"type": 0, "file": f"f_{a & 0x0FFFFFFF:06x}"}
    return {"type": ftype, "file": f"data_{(a >> 16) & 0xFF}", "blocks": ((a >> 24) & 3) + 1, "start": a & 0xFFFF}


class _Blocks:
    def __init__(self, read_file: Callable[[str], Optional[bytes]]):
        self.read_file = read_file
        self.cache: dict = {}

    def file(self, name: str) -> Optional[bytes]:
        if name not in self.cache:
            try:
                self.cache[name] = self.read_file(name)
            except Exception:  # noqa: BLE001
                self.cache[name] = None
        return self.cache[name]

    def read(self, a: int, size: Optional[int] = None) -> tuple[Optional[bytes], Optional[dict]]:
        d = _addr(a)
        if d is None:
            return None, None
        data = self.file(d["file"])
        if data is None:
            return None, d
        if d["type"] == 0:
            return (data if size is None else data[:size]), {**d, "offset": 0, "length": len(data)}
        bs = BLOCK_SIZES.get(d["type"])
        if not bs:
            return None, d
        off = BLOCK_HEADER + d["start"] * bs
        ln = d["blocks"] * bs if size is None else min(size, d["blocks"] * bs)
        return data[off:off + ln], {**d, "offset": off, "length": ln}


def _entry(blocks: _Blocks, a: int) -> Optional[tuple[CachedObject, int]]:
    raw, loc = blocks.read(a)
    if not raw or len(raw) < 256:
        return None
    (h, nxt, _rank, reuse, refetch, state, created, key_len, long_key) = struct.unpack_from("<IIIiiiqiI", raw, 0)
    sizes = struct.unpack_from("<4i", raw, 40)
    addrs = struct.unpack_from("<4I", raw, 56)
    flags = struct.unpack_from("<I", raw, 72)[0]
    if key_len <= 0 or key_len > 1_000_000:
        return None
    if long_key:
        kb, _ = blocks.read(long_key, key_len)
        key = (kb or b"").decode("utf-8", "replace")
    else:
        key = raw[96:96 + key_len].decode("utf-8", "replace")
    obj = CachedObject("chromium_blockfile", key, url_from_key(key))
    obj.times["created"] = webkit_time(created)
    obj.provenance = {"file": loc["file"], "offset": loc["offset"], "length": loc["length"], "entry_hash": f"{h:08x}",
                      "reuse_count": reuse, "refetch_count": refetch, "state": state, "flags": flags}
    if sizes[0] > 0 and addrs[0]:
        hb, hl = blocks.read(addrs[0], sizes[0])
        if hb:
            parse_response_info(hb, obj)
            obj.provenance["headers_at"] = {k: hl[k] for k in ("file", "offset") if k in hl}
    if sizes[1] > 0 and addrs[1]:
        d = _addr(addrs[1])
        obj.body_size = sizes[1]
        if d and d["type"] == 0:
            obj.body_ref = {"file": d["file"]}
            bb, _ = blocks.read(addrs[1], sizes[1])
            obj.body = bb
            obj.provenance["body_at"] = {"file": d["file"], "offset": 0, "length": sizes[1]}
        else:
            bb, bl = blocks.read(addrs[1], sizes[1])
            obj.body = bb
            if bl:
                obj.provenance["body_at"] = {"file": bl.get("file"), "offset": bl.get("offset"), "length": sizes[1]}
        if obj.body is None:
            obj.notes.append("body file not available")
    elif sizes[1] == 0:
        obj.body = b""
        obj.body_size = 0
    return obj, nxt


def parse_blockfile(read_file: Callable[[str], Optional[bytes]], limit: int = MAX_ENTRIES) -> Iterator[CachedObject]:
    """Walk the index hash table (and each bucket's chain). ``read_file(name)`` returns the bytes of a sibling file
    of the cache folder ('index', 'data_1', 'f_00002a' ...) or None. Entries whose files are missing are skipped."""
    blocks = _Blocks(read_file)
    idx = blocks.file("index")
    if not idx or not is_blockfile_index(idx):
        return
    table_len = struct.unpack_from("<i", idx, 28)[0] or 0x10000
    table_off = 368
    if table_len <= 0 or table_off + 4 * table_len > len(idx):
        table_len = max(0, (len(idx) - table_off) // 4)
    seen: set = set()
    n = 0
    for i in range(table_len):
        a = struct.unpack_from("<I", idx, table_off + 4 * i)[0]
        hops = 0
        while a and a not in seen and hops < 1000:
            seen.add(a)
            hops += 1
            r = _entry(blocks, a)
            if r is None:
                break
            obj, a = r
            obj.provenance["index_bucket"] = i
            yield obj
            n += 1
            if n >= limit:
                return


def index_header(idx: bytes) -> dict:
    if not is_blockfile_index(idx):
        return {}
    magic, version, n, nbytes, last_file, this_id, stats, table_len = struct.unpack_from("<IIiiiiIi", idx, 0)
    created = struct.unpack_from("<q", idx, 40)[0] if len(idx) >= 48 else 0
    return {"version": f"{version >> 16}.{version & 0xFFFF}", "entries": n, "table_len": table_len,
            "created": webkit_time(created)}
