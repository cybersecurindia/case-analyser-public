"""FSEvents (/.fseventsd/<16 hex digits>, also /System/Volumes/Data/.fseventsd): gzip-compressed pages of file-system
change records written by fseventsd.

Page: magic '1SLD' (v1, macOS ≤ 10.12), '2SLD' (v2, adds node id = inode / file id), '3SLD' (v3, macOS 14+, adds a
4-byte extra field), u32 unknown, u32 page length (incl. this 12-byte header). Record: NUL-terminated UTF-8 path,
u64 event id, u32 flags, [u64 node id], [u32 extra].

Records carry NO timestamp. Event ids increase monotonically across the volume; the page file's own modification
time (file system) is an upper bound for its records. One ``fs.event`` per record (capped), every record also as a
text line. Flag names follow the fseventsd on-disk mask as published by public FSEvents research (bit values are
facts of the format; no third-party code is used).
"""
from __future__ import annotations

import gzip
import io
import re
import struct
import zlib
from typing import Optional

from . import art

MAGICS = {b"1SLD": 1, b"2SLD": 2, b"3SLD": 3}
FLAGS = [(0x00000001, "Mount"), (0x00000002, "Unmount"), (0x00000020, "EndOfTransaction"),
         (0x00000800, "LastHardLinkRemoved"), (0x00001000, "HardLink"), (0x00004000, "SymbolicLink"),
         (0x00008000, "FileEvent"), (0x00010000, "PermissionChange"), (0x00020000, "ExtendedAttrModified"),
         (0x00040000, "ExtendedAttrRemoved"), (0x00100000, "DocumentRevisioning"), (0x00400000, "ItemCloned"),
         (0x01000000, "Created"), (0x02000000, "Removed"), (0x04000000, "InodeMetaMod"), (0x08000000, "Renamed"),
         (0x10000000, "ContentModified"), (0x20000000, "Exchange"), (0x40000000, "FinderInfoModified"),
         (0x80000000, "FolderCreated")]
MAX_OUT = 512 * 1024 * 1024


def flag_names(f: int) -> list[str]:
    names = [n for bit, n in FLAGS if f & bit]
    if not f & 0x00008000 and not f & 0x00004000 and not f & 0x00001000:
        names.insert(0, "FolderEvent")
    return names


def is_fsevents(name: str, path: Optional[str], head: bytes) -> bool:
    """gzip page file, or the already-decompressed pages (ingest expands gzip: child '<name>.out')."""
    if head[:2] != b"\x1f\x8b" and head[:4] not in MAGICS:
        return False
    p = (path or "").replace("\\", "/").lower()
    return bool(re.fullmatch(r"[0-9a-f]{16}(\.out)?", name.lower())) or "/.fseventsd/" in p


def decompress(raw: bytes) -> bytes:
    try:
        return gzip.GzipFile(fileobj=io.BytesIO(raw)).read(MAX_OUT)
    except (OSError, EOFError, zlib.error):
        d = zlib.decompressobj(16 + zlib.MAX_WBITS)   # truncated stream: keep what decompressed
        try:
            return d.decompress(raw, MAX_OUT)
        except zlib.error:
            return b""


def iter_records(data: bytes):
    off = 0
    while off + 12 <= len(data):
        ver = MAGICS.get(data[off:off + 4])
        if not ver:
            break
        plen = struct.unpack_from("<I", data, off + 8)[0]
        end = min(len(data), off + plen) if plen >= 12 else len(data)
        p = off + 12
        tail = 12 + (8 if ver >= 2 else 0) + (4 if ver >= 3 else 0)
        while p < end:
            z = data.find(b"\0", p, end)
            if z < 0 or z + 1 + tail > end:
                break
            path = data[p:z].decode("utf-8", "replace")
            q = z + 1
            eid, flags = struct.unpack_from("<QI", data, q)
            node = struct.unpack_from("<Q", data, q + 12)[0] if ver >= 2 else None
            extra = struct.unpack_from("<I", data, q + 20)[0] if ver >= 3 else None
            yield ver, path, eid, flags, node, extra
            p = q + tail
        off = end if plen >= 12 else len(data)


def parse(raw: bytes, name: str, limit: int, max_text: int) -> Optional[dict]:
    data = decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
    if data[:4] not in MAGICS:
        return None
    arts, lines, ntext = [], [], 0
    n = 0
    versions = set()
    lo = hi = None
    for ver, path, eid, flags, node, extra in iter_records(data):
        n += 1
        versions.add(ver)
        lo = eid if lo is None else min(lo, eid)
        hi = eid if hi is None else max(hi, eid)
        fl = flag_names(flags)
        if ntext < max_text:
            lines.append(f"{eid:016x} {'|'.join(fl)} {path}")
            ntext += len(lines[-1]) + 1
        if len(arts) < limit:
            arts.append(art("fs.event", None, f"FSEvents: {','.join(f for f in fl if f not in ('FileEvent', 'FolderEvent'))}"
                            f" /{path}", {"path": "/" + path.lstrip("/"), "event_id": eid, "event_id_hex": "%016x" % eid,
                                          "flags": "0x%08X" % flags, "flag_names": fl, "node_id": node,
                                          "record_version": ver, "page_file": name,
                                          "ts_basis": "none stored - order by event_id; page file modification "
                                                      "time is an upper bound"},
                            f"fsevents:{name}:{eid:x}", "fsevents"))
    meta = {"os_artifact": "fsevents", "fsevents_records": n, "fsevents_versions": sorted(versions),
            "fsevents_first_event_id": "%016x" % lo if lo is not None else None,
            "fsevents_last_event_id": "%016x" % hi if hi is not None else None,
            "support_note": "FSEvents page file: every record indexed as text and stored as fs.event (no per-record "
                            "time exists in the format)."}
    if n > len(arts):
        meta["artifacts_dropped"] = n - len(arts)
    return {"artifacts": arts, "text": f"FSEvents {name}: {n} records\n" + "\n".join(lines), "meta": meta}
