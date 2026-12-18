"""ShimCache / AppCompatCache (SYSTEM hive: ControlSet00N\\Control\\Session Manager\\AppCompatCache).

Formats (all decoded from the value bytes, never from the Windows version string):

  * XP (32-bit)            magic 0xDEADBEEF, 0x190-byte header, 552-byte entries (path, last modified, size,
                           last update)
  * Server 2003 / Vista /  magic 0xBADC0FFE, 8-byte header, 24-byte (x86) or 32-byte (x64) entries
    Server 2008
  * Windows 7 / 2008 R2    magic 0xBADC0FEE, 0x80-byte header, 32-byte (x86) or 48-byte (x64) entries
  * Windows 8.0 / 8.1      0x80-byte header, entries tagged '00ts' (8.0) / '10ts' (8.1) with package + flags
  * Windows 10 / 11        header size 0x30 or 0x34 (first DWORD), entries tagged '10ts'

What ShimCache proves (docs/validation/os-artifacts.md): the file was PRESENT on the system and seen by the
application-compatibility engine (on Windows 7 also flagged executed by CSRSS via InsertFlags 0x2). From Windows 8
on, presence in ShimCache is NOT proof of execution. The stored time is the FILE's last-modified time ($STANDARD_
INFORMATION) at the time it was cached - never the execution time. Entries are ordered most recent first
(``position`` 0 = newest insertion). The cache is written to the registry only at shutdown / reboot.
"""
from __future__ import annotations

import re
import struct
from typing import Optional

from ._common import filetime, iso

FMT_NOTE = {
    "xp": "Windows XP (32-bit)",
    "vista_x86": "Server 2003 / Vista / 2008 (x86)",
    "vista_x64": "Server 2003 / Vista / 2008 (x64)",
    "win7_x86": "Windows 7 / Server 2008 R2 (x86)",
    "win7_x64": "Windows 7 / Server 2008 R2 (x64)",
    "win8.0": "Windows 8.0 / Server 2012",
    "win8.1": "Windows 8.1 / Server 2012 R2",
    "win10": "Windows 10 / 11 / Server 2016+",
}
TS_BASIS = ("file last-modified time ($STANDARD_INFORMATION) recorded when the entry was cached - NOT an execution "
            "time")


def _clean(p: str) -> str:
    p = p.replace("\x00", "")
    if p.startswith("\\??\\"):
        p = p[4:]
    return p


def _u16(b: bytes, off: int, n: int) -> str:
    if off < 0 or n <= 0 or off + n > len(b):
        return ""
    return _clean(b[off:off + n].decode("utf-16-le", "replace"))


def _entry(fmt: str, pos: int, path: str, mod: Optional[float], **extra) -> dict:
    d = {"format": fmt, "position": pos, "path": path, "last_modified": iso(mod), "_ts": mod}
    d.update({k: v for k, v in extra.items() if v is not None})
    return d


def parse(b: bytes, limit: int = 100_000) -> tuple[Optional[str], list[dict]]:
    """Value bytes -> (format id, entries). Unknown formats return (None, []). Entries carry '_ts' (epoch)."""
    if len(b) < 8:
        return None, []
    magic = struct.unpack_from("<I", b, 0)[0]
    try:
        if magic == 0xDEADBEEF:
            return "xp", _xp(b, limit)
        if magic == 0xBADC0FFE:
            return _vista(b, limit)
        if magic == 0xBADC0FEE:
            return _win7(b, limit)
        if magic in (0x30, 0x34) and b[magic:magic + 4] == b"10ts":
            return "win10", _win10(b, magic, limit)
        if magic == 0x80 and b[0x80:0x84] in (b"00ts", b"10ts"):
            return ("win8.0" if b[0x80:0x84] == b"00ts" else "win8.1"), _win8(b, limit)
    except (struct.error, IndexError):
        pass
    # tolerate unknown header sizes: find the first entry tag
    for tag in (b"10ts", b"00ts"):
        i = b.find(tag, 0, 0x200)
        if i > 0:
            try:
                if i in (0x30, 0x34) or tag == b"10ts" and i < 0x80:
                    return "win10", _win10(b, i, limit)
                return ("win8.0" if tag == b"00ts" else "win8.1"), _win8(b, limit, i)
            except (struct.error, IndexError):
                return None, []
    return None, []


def _xp(b: bytes, limit: int) -> list[dict]:
    n = struct.unpack_from("<I", b, 4)[0]
    out = []
    off = 0x190
    for i in range(min(n, 96, limit)):
        if off + 552 > len(b):
            break
        path = _clean(b[off:off + 528].decode("utf-16-le", "replace").split("\x00", 1)[0])
        mod = filetime(b[off + 528:off + 536])
        size = struct.unpack_from("<Q", b, off + 536)[0]
        upd = filetime(b[off + 544:off + 552])
        if path:
            out.append(_entry("xp", i, path, mod, file_size=size, last_update=iso(upd)))
        off += 552
    return out


def _plausible_path(b: bytes, length: int, off: int) -> bool:
    return 0 < length <= 2048 and length % 2 == 0 and 0 < off and off + length <= len(b)


def _vista(b: bytes, limit: int) -> tuple[str, list[dict]]:
    n = struct.unpack_from("<I", b, 4)[0]
    # x64 entries are 32 bytes (path offset is a QWORD), x86 24 bytes
    ln, _mx, _pad, po64 = struct.unpack_from("<HHIQ", b, 8)
    x64 = _plausible_path(b, ln, po64) if len(b) >= 40 else False
    out = []
    size, off = (32, 8) if x64 else (24, 8)
    for i in range(min(n, limit)):
        if off + size > len(b):
            break
        if x64:
            ln, _mx, _pad, po, mod, extra = struct.unpack_from("<HHIQQQ", b, off)
        else:
            ln, _mx, po, mod, extra = struct.unpack_from("<HHIQQ", b, off)
        path = _u16(b, po, ln)
        if path:
            ins, shim = extra & 0xFFFFFFFF, extra >> 32
            out.append(_entry("vista_x64" if x64 else "vista_x86", i, path, filetime(mod), insert_flags=ins,
                              shim_flags=shim, file_size_or_flags=extra))
        off += size
    return ("vista_x64" if x64 else "vista_x86"), out


def _win7(b: bytes, limit: int) -> tuple[str, list[dict]]:
    n = struct.unpack_from("<I", b, 4)[0]
    off = 0x80
    ln, _mx, _pad, po64 = struct.unpack_from("<HHIQ", b, off)
    x64 = _plausible_path(b, ln, po64)
    out = []
    size = 48 if x64 else 32
    for i in range(min(n, limit)):
        if off + size > len(b):
            break
        if x64:
            ln, _mx, _pad, po, mod, ins, shim, dsz, doff = struct.unpack_from("<HHIQQIIQQ", b, off)
        else:
            ln, _mx, po, mod, ins, shim, dsz, doff = struct.unpack_from("<HHIQIIII", b, off)
        path = _u16(b, po, ln)
        if path:
            out.append(_entry("win7_x64" if x64 else "win7_x86", i, path, filetime(mod), insert_flags=ins,
                              shim_flags=shim, executed_flag=bool(ins & 0x2), data_size=dsz or None))
        off += size
    return ("win7_x64" if x64 else "win7_x86"), out


def _win8(b: bytes, limit: int, start: int = 0x80) -> list[dict]:
    out = []
    off = start
    i = 0
    while off + 12 <= len(b) and i < limit:
        sig = b[off:off + 4]
        if sig not in (b"00ts", b"10ts"):
            break
        esize = struct.unpack_from("<I", b, off + 8)[0]
        p = off + 12
        ln = struct.unpack_from("<H", b, p)[0]
        path = _u16(b, p + 2, ln)
        p += 2 + ln
        pl = struct.unpack_from("<H", b, p)[0]
        pkg = _u16(b, p + 2, pl)
        p += 2 + pl
        ins, shim = struct.unpack_from("<II", b, p)
        mod = filetime(b[p + 8:p + 16])
        dsz = struct.unpack_from("<I", b, p + 16)[0]
        if path:
            out.append(_entry("win8.0" if sig == b"00ts" else "win8.1", i, path, mod,
                              package=pkg or None, insert_flags=ins, shim_flags=shim,
                              executed_flag=bool(ins & 0x2), data_size=dsz or None))
        i += 1
        off += 12 + esize
    return out


def _win10(b: bytes, start: int, limit: int) -> list[dict]:
    out = []
    off = start
    i = 0
    while off + 12 <= len(b) and i < limit:
        if b[off:off + 4] != b"10ts":
            break
        esize = struct.unpack_from("<I", b, off + 8)[0]
        p = off + 12
        ln = struct.unpack_from("<H", b, p)[0]
        raw = _u16(b, p + 2, ln)
        p += 2 + ln
        mod = filetime(b[p:p + 8])
        dsz = struct.unpack_from("<I", b, p + 8)[0]
        data = b[p + 12:p + 12 + dsz]
        path, pkg = raw, None
        if "\t" in raw:   # packaged (UWP) apps: '<n>\t<package>\t<...>'
            parts = raw.split("\t")
            pkg, path = raw, parts[-1] or raw
        # last DWORD of the data blob: 1 is widely reported as an 'executed' marker on Win10/11 (unverified, see doc)
        flag = struct.unpack_from("<I", data, len(data) - 4)[0] if len(data) >= 4 else None
        if raw:
            out.append(_entry("win10", i, path, mod, package=pkg, data_size=dsz or None,
                              data_flag=flag if flag in (0, 1) else None))
        i += 1
        off += 12 + esize
    return out


def add_from_system(h, c) -> None:
    """Called by registry.parse_system: every ControlSet's AppCompatCache value (identical copies skipped)."""
    seen = set()
    total = 0
    fmts = set()
    for k in h.root.subkeys():
        if not re.match(r"(?i)controlset\d{3}$", k.name):
            continue
        for sub, vname in (("Control\\Session Manager\\AppCompatCache", "AppCompatCache"),
                           ("Control\\Session Manager\\AppCompatibility", "AppCompatCache")):
            key = k.get(sub)
            v = key.value(vname) if key is not None else None
            if v is None or not isinstance(v.raw, bytes) or not v.raw:
                continue
            digest = hash(v.raw)
            if digest in seen:
                continue
            seen.add(digest)
            fmt, entries = parse(v.raw, c.arts.limit)
            if fmt is None:
                c.meta.setdefault("shimcache_unrecognised", []).append(f"{k.name}\\{sub}")
                continue
            fmts.add(fmt)
            for e in entries:
                path = e["path"]
                short = re.split(r"[\\/]", path)[-1] or path
                e.update({"name": short, "control_set": k.name, "key_last_written": iso(key.last_written),
                          "format_name": FMT_NOTE.get(fmt), "ts_basis": TS_BASIS,
                          "execution_note": ("Windows 7 and earlier: insert flag 0x2 = executed (CSRSS). Windows 8+: "
                                             "presence is NOT proof of execution.")})
                mod = e.pop("_ts", None)
                c.add("win.shimcache", mod, f"ShimCache #{e['position']}: {path}", e, f"{k.name}\\{sub}",
                      f"{vname}#{e['position']}")
                total += 1
    if total:
        c.meta["shimcache_entries"] = total
        c.meta["shimcache_formats"] = sorted(fmts)


def recentfilecache(data: bytes, name: str, limit: int) -> Optional[dict]:
    """RecentFileCache.bcf (Windows 7 / 2008 R2, Windows\\AppCompat\\Programs): paths of executables recently run or
    installed (written by the Application Experience service; predecessor of Amcache). Header 20 bytes
    (magic FE FF EE FF 11 22 00 00 03 00 00 00 01 00 00 00 ...), then {u32 length in chars, UTF-16 path, NUL}."""
    from ._common import art
    if len(data) < 24 or data[:4] != b"\xfe\xff\xee\xff":
        return None
    out = []
    p = 20
    while p + 4 <= len(data) and len(out) < limit:
        n = struct.unpack_from("<I", data, p)[0]
        if n == 0 or n > 4096 or p + 4 + n * 2 > len(data):
            break
        path = data[p + 4:p + 4 + n * 2].decode("utf-16-le", "replace")
        p += 4 + n * 2 + 2
        short = re.split(r"[\\/]", path)[-1]
        out.append(art("win.amcache", None, f"RecentFileCache: {path}",
                       {"kind": "recentfilecache", "path": path, "name": short, "position": len(out),
                        "ts_basis": "none stored (file modification time = last update)"},
                       f"recentfilecache:{name}:{len(out)}", "recentfilecache"))
    return {"artifacts": out, "text": "RecentFileCache.bcf\n" + "\n".join(a["data"]["path"] for a in out),
            "meta": {"windows_artifact": "recentfilecache", "entries": len(out)}}
