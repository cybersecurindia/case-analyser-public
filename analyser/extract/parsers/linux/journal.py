"""systemd journal files (/var/log/journal/<machine-id>/*.journal, *.journal~) - own reader of the documented
binary format (systemd docs/JOURNAL_FILE_FORMAT.md; no libsystemd needed).

Method: validate the header ('LPKSHHRH'), then walk the object arena LINEARLY from header_size (every object is
8-byte aligned with a 16-byte ObjectHeader {type, flags, size}). ENTRY objects give seqnum, realtime (µs since the
Unix epoch, UTC), monotonic time and boot id plus the offsets of their DATA objects ('FIELD=value' payloads, possibly
XZ / LZ4 / ZSTD compressed). Walking the arena instead of the entry-array chain also reads entries of files that were
not closed cleanly (state ONLINE, or '*.journal~' files renamed after corruption) up to the first unreadable object.
Supports regular and COMPACT (systemd 252+) layouts and keyed hashes (hashes are not verified).

Every entry is one line of item text ('<UTC> host ident[pid]: MESSAGE'); curated events (syslog.classify: SSH
logons, sudo, sessions, account changes, USB, boots ...) are stored as artifacts with their journal cursor
(seqnum + boot id) in the locator.
"""
from __future__ import annotations

import lzma
import struct
import uuid
from typing import Optional

from ..os_common import iso, lz4_block
from .syslog import Curator

SIG = b"LPKSHHRH"
INC_XZ, INC_LZ4, INC_KEYED, INC_ZSTD, INC_COMPACT = 1, 2, 4, 8, 16
OBJ_DATA, OBJ_FIELD, OBJ_ENTRY = 1, 2, 3
F_XZ, F_LZ4, F_ZSTD = 1, 2, 4
STATES = {0: "OFFLINE", 1: "ONLINE", 2: "ARCHIVED"}
MAX_FILE = 2 * 1024 * 1024 * 1024
KEEP = ("MESSAGE", "_HOSTNAME", "SYSLOG_IDENTIFIER", "_COMM", "_PID", "_UID", "PRIORITY", "_EXE", "_CMDLINE",
        "_SYSTEMD_UNIT", "_TRANSPORT", "_SOURCE_REALTIME_TIMESTAMP", "_AUDIT_LOGINUID", "_BOOT_ID")


def is_journal(head: bytes) -> bool:
    return head[:8] == SIG and len(head) >= 208


def _uuid(b: bytes) -> str:
    return str(uuid.UUID(bytes=bytes(b))) if len(b) == 16 else ""


def header(b: bytes) -> dict:
    (compat, incompat, state) = struct.unpack_from("<IIB", b, 8)
    hsize, arena = struct.unpack_from("<QQ", b, 88)
    tail_obj, n_obj, n_ent = struct.unpack_from("<QQQ", b, 136)
    head_rt, tail_rt = struct.unpack_from("<QQ", b, 184)
    return {"compatible_flags": compat, "incompatible_flags": incompat, "state": STATES.get(state, str(state)),
            "file_id": _uuid(b[24:40]), "machine_id": _uuid(b[40:56]).replace("-", ""),
            "tail_entry_boot_id": _uuid(b[56:72]), "header_size": hsize, "arena_size": arena,
            "tail_object_offset": tail_obj, "n_objects": n_obj, "n_entries": n_ent,
            "head_entry_realtime": iso(head_rt / 1e6) if head_rt else None,
            "tail_entry_realtime": iso(tail_rt / 1e6) if tail_rt else None,
            "compact": bool(incompat & INC_COMPACT), "keyed_hash": bool(incompat & INC_KEYED)}


def _decompress(flags: int, payload: bytes) -> Optional[bytes]:
    try:
        if flags & F_XZ:
            return lzma.decompress(payload)
        if flags & F_LZ4:
            n = struct.unpack_from("<Q", payload, 0)[0]
            return lz4_block(payload[8:], max_out=max(n, 1))[:n]
        if flags & F_ZSTD:
            import zstandard
            return zstandard.ZstdDecompressor().decompressobj().decompress(payload)
    except Exception:  # noqa: BLE001 - one bad object never stops the walk
        return None
    return payload


def iter_entries(b: bytes, h: dict):
    """Yields (offset, seqnum, realtime_us, monotonic_us, boot_id, fields dict)."""
    compact = h["compact"]
    end = min(len(b), h["header_size"] + h["arena_size"]) if h["arena_size"] else len(b)
    cache: dict = {}

    def data_at(off: int) -> Optional[bytes]:
        if off in cache:
            return cache[off]
        if off + 16 > len(b):
            return None
        t, fl = b[off], b[off + 1]
        size = struct.unpack_from("<Q", b, off + 8)[0]
        if t != OBJ_DATA or size < 64 or off + size > len(b):
            return None
        start = off + (72 if compact else 64)
        v = _decompress(fl, b[start:off + size])
        if len(cache) < 200_000:
            cache[off] = v
        return v
    off = h["header_size"]
    while off + 16 <= end:
        t = b[off]
        size = struct.unpack_from("<Q", b, off + 8)[0]
        if t == 0 or size < 16 or off + size > len(b):
            break
        if t == OBJ_ENTRY and size >= 64:
            seq, rt, mono = struct.unpack_from("<QQQ", b, off + 16)
            boot = _uuid(b[off + 40:off + 56])
            fields: dict = {}
            p, stop = off + 64, off + size
            step = 4 if compact else 16
            while p + step <= stop:
                o = struct.unpack_from("<I" if compact else "<Q", b, p)[0]
                p += step
                v = data_at(o)
                if not v or b"=" not in v[:256]:
                    continue
                k, _, val = v.partition(b"=")
                ks = k.decode("ascii", "replace")
                if ks in KEEP or ks.startswith(("USER_", "UNIT", "COREDUMP_EXE")):
                    fields.setdefault(ks, val.decode("utf-8", "replace"))
            yield off, seq, rt, mono, boot, fields
        off += (size + 7) & ~7


def parse(opener, name: str, size: int, limit: int, max_text: int) -> Optional[dict]:
    with opener() as f:
        b = f.read(MAX_FILE)
    if not is_journal(b):
        return None
    h = header(b)
    cur = Curator(limit, name, "journal")
    lines, ntext, n = [], 0, 0
    first = last = None
    units: dict = {}
    for off, seq, rt, mono, boot, fd in iter_entries(b, h):
        n += 1
        ts = rt / 1e6 if rt else None
        if ts:
            first = ts if first is None else min(first, ts)
            last = ts if last is None else max(last, ts)
        ident = fd.get("SYSLOG_IDENTIFIER") or fd.get("_COMM") or ""
        msg = fd.get("MESSAGE", "")
        host = fd.get("_HOSTNAME", "")
        pid = fd.get("_PID")
        if fd.get("_SYSTEMD_UNIT"):
            units[fd["_SYSTEMD_UNIT"]] = units.get(fd["_SYSTEMD_UNIT"], 0) + 1
        if ntext < max_text:
            ln = f"{iso(ts) or '-'} {host} {ident}{f'[{pid}]' if pid else ''}: {msg}"
            lines.append(ln[:2000])
            ntext += len(lines[-1]) + 1
        cur.feed(ts, None, host, ident, pid, msg, f"journal:{h['machine_id']}:{boot}:{seq}",
                 {"seqnum": seq, "boot_id": boot, "monotonic_us": mono, "uid": fd.get("_UID"),
                  "exe": fd.get("_EXE"), "unit": fd.get("_SYSTEMD_UNIT"), "priority": fd.get("PRIORITY"),
                  "ts_basis": "journal entry realtime (UTC, microseconds)"})
    meta = {"os_artifact": "systemd_journal", "journal": h, "journal_entries_read": n,
            "journal_first": iso(first), "journal_last": iso(last), "curated_events": len(cur.items),
            "journal_units": dict(sorted(units.items(), key=lambda kv: -kv[1])[:40]),
            "support_note": "systemd journal read by the built-in reader (linear object walk); every entry indexed "
                            "as text, curated events stored as artifacts; times UTC."}
    if h["n_entries"] and n < h["n_entries"]:
        meta["journal_note"] = f"{n} of {h['n_entries']} entries read (file truncated or damaged after that point)"
    if cur.dropped:
        meta["artifacts_dropped"] = cur.dropped
    text = (f"systemd journal (machine {h['machine_id']}, state {h['state']}): {n} entries\n" + "\n".join(lines))
    return {"artifacts": cur.items, "text": text, "meta": meta, "doc_time": first,
            "entities": [("ip", x, x) for x in dict.fromkeys(cur.ips)]}

