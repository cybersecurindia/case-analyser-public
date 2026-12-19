"""Windows Explorer thumbnail caches.

thumbcache_<size>.db (Windows Vista .. 11; %LOCALAPPDATA%\\Microsoft\\Windows\\Explorer):
  file header   'CMMM', uint32 format version (20 Vista, 21 Win 7, 26/28/30 Win 8, 31 Win 8.1, 32 Win 10/11),
                uint32 cache type; Vista/7: uint32 first entry offset, uint32 first free offset, uint32 entry count;
                Win 8+: uint32 unknown, uint32 first entry offset, uint32 first free offset
  cache entry   'CMMM', uint32 entry size, uint64 entry hash (the "cache id"),
                Vista: 8-byte UTF-16 extension; then uint32 identifier size, uint32 padding size, uint32 data size,
                Win 8+: uint32 width, uint32 height; uint32 unknown; uint64 data checksum, uint64 header checksum;
                identifier (UTF-16, normally the hash in hex), padding, data (JPEG / PNG / BMP).
  thumbcache_idx.db ('IMMM') is the index; it holds no pictures and is not expanded.

Thumbs.db / ehthumbs.db (Windows 95 .. XP folders; still written on network shares): OLE compound file with a
'Catalog' stream (uint16 header length, uint16 version, uint32 count, uint32 width, uint32 height; then per entry
uint32 length, uint32 id, FILETIME modified, UTF-16 file name) and one stream per thumbnail named by the reversed
decimal id ("1", "21" for id 12 ...). A thumbnail stream has a small header (uint32 header length, uint32 ?,
uint32 data size) followed by the JPEG. Windows 7+ Thumbs.db uses streams named '256_<hash>' etc. (no catalog).

The value: thumbnails survive deletion of the source picture. Linking an entry to its source file would need the
Windows Search database (not attempted); the case-level matching is done at ingest finalise
(analyser/features/media_artifacts.py: identical SHA-256 / perceptual-hash lead, deleted-source marking).
"""
from __future__ import annotations

import io
import re
import struct
from typing import Iterator, Optional

VERSIONS = {20: "Windows Vista", 21: "Windows 7", 26: "Windows 8", 28: "Windows 8", 30: "Windows 8",
            31: "Windows 8.1", 32: "Windows 10/11"}
MAX_ENTRIES = 200_000


def is_thumbcache(head: bytes) -> bool:
    return head[:4] == b"CMMM" and len(head) >= 24 and struct.unpack_from("<I", head, 4)[0] in range(20, 40)


def is_thumbcache_index(head: bytes) -> bool:
    return head[:4] == b"IMMM"


def is_thumbsdb_name(name: str) -> bool:
    return (name or "").lower() in ("thumbs.db", "ehthumbs.db", "ehthumbs_vista.db")


def image_ext(b: bytes) -> str:
    if b[:3] == b"\xff\xd8\xff":
        return "jpg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if b[:2] == b"BM":
        return "bmp"
    return "bin"


def _header(data: bytes) -> dict:
    ver, ctype = struct.unpack_from("<II", data, 4)
    if ver <= 21:
        first, free, count = struct.unpack_from("<III", data, 12)
    else:
        _unk, first, free = struct.unpack_from("<III", data, 12)
        count = None
    return {"version": ver, "windows": VERSIONS.get(ver, f"unknown version {ver}"), "cache_type": ctype,
            "first_entry": first, "free_offset": free, "declared_entries": count}


def parse_thumbcache(data: bytes) -> tuple[dict, list[dict]]:
    """-> (header, entries). Each entry: offset, size, hash (16 hex), identifier, width/height (Win 8+), extension
    (Vista), data_offset, data_size, image (bytes or None), ext, empty (no data: placeholder entry)."""
    if not is_thumbcache(data):
        raise ValueError("not a thumbcache file")
    h = _header(data)
    ver = h["version"]
    hdr_len = 56 if ver != 21 else 48
    pos = h["first_entry"] if 24 <= h["first_entry"] < len(data) else 24
    entries = []
    n = 0
    while pos + hdr_len <= len(data) and n < MAX_ENTRIES:
        if data[pos:pos + 4] != b"CMMM":
            nxt = data.find(b"CMMM", pos + 1)   # damaged / overwritten area: resynchronise
            if nxt < 0:
                break
            h.setdefault("resynchronised_at", []).append(pos)
            pos = nxt
            continue
        size, ehash = struct.unpack_from("<IQ", data, pos + 4)
        e = {"offset": pos, "size": size, "hash": f"{ehash:016x}"}
        p = pos + 16
        if ver == 20:
            e["extension"] = data[p:p + 8].decode("utf-16-le", "replace").strip("\x00")
            p += 8
        id_size, pad_size, data_size = struct.unpack_from("<III", data, p)
        p += 12
        if ver >= 26:
            e["width"], e["height"] = struct.unpack_from("<II", data, p)
            p += 8
        p += 4 + 16    # unknown, data checksum, header checksum
        if size < hdr_len or id_size > 0x10000 or pos + size > len(data) + 8:
            pos += 4
            continue
        ident = data[p:p + id_size].decode("utf-16-le", "replace").strip("\x00")
        dstart = p + id_size + pad_size
        img = data[dstart:dstart + data_size] if data_size else b""
        e.update({"identifier": ident, "data_offset": dstart, "data_size": data_size,
                  "empty": data_size == 0})
        if data_size:
            e["image"] = img
            e["ext"] = image_ext(img)
        entries.append(e)
        n += 1
        pos += size if size > 0 else hdr_len
    return h, entries


# ============================================================================================ Thumbs.db
def _reverse_id(stream: str) -> Optional[int]:
    return int(stream[::-1]) if stream.isdigit() else None


def parse_catalog(b: bytes) -> tuple[dict, dict]:
    if len(b) < 16:
        return {}, {}
    hl, ver, count, w, hgt = struct.unpack_from("<HHIII", b, 0)
    info = {"catalog_version": ver, "count": count, "thumb_width": w, "thumb_height": hgt}
    out: dict = {}
    pos = hl or 16
    while pos + 16 <= len(b) and len(out) < MAX_ENTRIES:
        ln, ident = struct.unpack_from("<II", b, pos)
        if ln < 16 or pos + ln > len(b):
            break
        ft = struct.unpack_from("<Q", b, pos + 8)[0]
        raw = b[pos + 16:pos + ln]
        end = 0
        while end + 1 < len(raw) and raw[end:end + 2] != b"\x00\x00":
            end += 2
        name = raw[:end].decode("utf-16-le", "replace")
        out[ident] = {"name": name, "filetime": ft}
        pos += ln
    return info, out


def parse_thumbsdb(data: bytes) -> tuple[dict, list[dict]]:
    import olefile
    from ..windows._common import filetime, iso
    ole = olefile.OleFileIO(io.BytesIO(data))
    try:
        streams = ["/".join(s) for s in ole.listdir(streams=True, storages=False)]
        info, catalog = ({}, {})
        if ole.exists("Catalog"):
            info, catalog = parse_catalog(ole.openstream("Catalog").read())
        entries = []
        for s in sorted(streams, key=lambda x: (len(x), x)):
            if s.lower() == "catalog" or "/" in s:
                continue
            raw = ole.openstream(s).read()
            start = -1
            declared = None
            if len(raw) >= 12:
                hl = struct.unpack_from("<I", raw, 0)[0]
                if 8 <= hl <= 64 and raw[hl:hl + 3] == b"\xff\xd8\xff":
                    start = hl
                    declared = struct.unpack_from("<I", raw, 8)[0]
            if start < 0:
                for sig in (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"BM"):
                    i = raw.find(sig, 0, 256)
                    if i >= 0:
                        start = i
                        break
            if start < 0:
                continue
            img = raw[start:start + declared] if declared and start + declared <= len(raw) else raw[start:]
            ident = _reverse_id(s)
            cat = catalog.get(ident) if ident is not None else None
            ft = filetime(cat["filetime"]) if cat else None
            entries.append({"stream": s, "id": ident, "original_name": cat["name"] if cat else None,
                            "source_modified": iso(ft), "source_modified_ts": ft, "image": img,
                            "ext": image_ext(img), "data_size": len(img), "stream_offset": start,
                            "hash": None, "empty": False})
        info["streams"] = len(streams)
        return info, entries
    finally:
        ole.close()


def is_thumbsdb(data_head: bytes, name: str) -> bool:
    return data_head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" and is_thumbsdb_name(re.split(r"[\\/]", name)[-1])
