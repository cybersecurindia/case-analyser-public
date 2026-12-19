"""Windows forensic artifact parsers (analyser/extract/parsers/windows).

``run(opener, name, size, ti, opts)`` is called by analyse() for every object that MAY be a Windows artifact. It
recognises artifacts by CONTENT (signatures / structure); names are only used where the format has no signature
($I recycle files, $UsnJrnl:$J, $LogFile, Jump List AppID files). So the same files work whether they come from a disk
image or from a logical folder exported by a lab tool ("SYSTEM", "SYSTEM.hiv", "ravi_NTUSER.DAT", "$J" …).

Returns an analyse-result dict ``{text, meta, artifacts, doc_time, entities}`` or None (not a Windows artifact, or
the parser failed — the generic extractor then runs as before, so nothing is ever lost).

Modules: regf (own hive reader) + registry (SYSTEM / SOFTWARE / SAM / NTUSER / UsrClass / Amcache), evtx
(libevtx-python), lnk (LNK + Jump Lists; olefile), fileart (Prefetch via libscca-python, Recycle Bin, SRUM via
libesedb-python, $UsnJrnl:$J, $LogFile summary), shellitems (shell item lists for ShellBags / LNK / MRUs).

os-artifacts additions: shimcache (AppCompatCache + RecentFileCache.bcf), tasks (task XML / .job / TaskCache), activities
(Timeline ActivitiesCache.db), defender (MPLog / Detection History), remote_access (AnyDesk / TeamViewer / RDP client),
wmi (OBJECTS.DATA consumers, best effort), usbextra (setupapi.dev.log / EMDMgmt), pshistory (PSReadLine history).
Items the recognisers below do not claim are offered to ``parsers/os_dispatch.py`` (those new Windows modules plus
the macOS and Linux parsers), so this module's ``run`` is the single per-item OS-artifact hook used by analyse().
"""
from __future__ import annotations

import re
from typing import Optional

HEAD = 4096
MAX_HIVE = 1024 * 1024 * 1024
LNK_SIG = b"L\x00\x00\x00\x01\x14\x02\x00\x00\x00\x00\x00\xc0\x00\x00\x00\x00\x00\x00\x46"
OLE_SIG = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
ESE_SIG = b"\xef\xcd\xab\x89"
CANDIDATE_EXTS = {"regf", "evtx", "lnk", "ole", "edb", ""}
CANDIDATE_CATS = {"Unknown", "Data File", "Log", "Database", "Mail Store", "Executable"}


def _base(name: str) -> str:
    return re.split(r"[\\/]", name or "")[-1]


def candidate(name: str, ti) -> bool:
    """Cheap pre-filter (no I/O) so ordinary documents never pay for an extra read."""
    ext = getattr(ti, "ext", "") or ""
    if ext in CANDIDATE_EXTS or getattr(ti, "category", "") in CANDIDATE_CATS:
        return True
    low = _base(name).lower()
    return low.startswith("$") or low.endswith((".pf", "destinations-ms", ".dat", ".hve", ".evtx", ".lnk"))


def detect(name: str, head: bytes, size: int = 0) -> Optional[str]:
    low = _base(name).lower()
    if head[:4] == b"regf":
        return "registry"
    if head[:8] == b"ElfFile\x00":
        return "evtx"
    if head[:20] == LNK_SIG:
        return "lnk"
    if head[:4] == b"MAM\x04" or head[4:8] == b"SCCA":
        return "prefetch"
    if low.endswith(".automaticdestinations-ms") and head[:8] == OLE_SIG:
        return "jumplist_auto"
    if low.endswith(".customdestinations-ms"):
        return "jumplist_custom"
    if head[4:8] == ESE_SIG and "srudb" in low:
        return "srum"
    if low.startswith("$i") and 24 <= len(head) <= 4096 and head[:8] in (b"\x01" + b"\0" * 7, b"\x02" + b"\0" * 7):
        return "recycle_i"
    if low == "info2" and len(head) >= 20 and head[12:16] == b"\x20\x03\x00\x00":
        return "info2"
    if low in ("$j", "$usnjrnl:$j", "$usnjrnl.$j", "$usnjrnl_$j", "usnjrnl", "usnjrnl.raw", "$usnjrnl$j") or \
            low.endswith(":$j") or (low.startswith("$usnjrnl") and "$j" in low):
        return "usn"
    if low in ("$logfile", "logfile.dat", "$logfile.bin") and head[:4] in (b"RSTR", b"CHKD"):
        return "logfile"
    # objects recovered by carving (analyser/image/carve/carvers_misc.py) carry no original name
    if head[:8] == b"ElfChnk\x00":
        return "evtx_chunk"
    if low.startswith("carved_") and low.endswith(".usn"):
        return "usn"
    if low.startswith("carved_") and low.endswith(".ri") and head[:1] in (b"\x01", b"\x02") \
            and head[1:8] == b"\x00" * 7:
        return "recycle_i"
    return None


def run(opener, name: str, size: int, ti, opts) -> Optional[dict]:
    from .. import os_dispatch   # os-artifacts: new Windows modules + macOS + Linux (parsers/os_dispatch.py)
    from .. import documents     # document-artifacts (parsers/documents): notes, unsaved buffers, recent docs
    if documents.candidate(name, ti, opts):
        with opener() as f:
            dhead = f.read(HEAD)
        r = documents.run(opener, name, size, ti, opts, dhead)
        if r is not None:
            return r
    from .. import media_artifacts   # media-artifacts: thumbnail caches, Quick Look, players, browser caches
    if media_artifacts.candidate(name, ti, opts):
        r = media_artifacts.run(opener, name, size, ti, opts)
        if r is not None:
            return r
    win = candidate(name, ti)
    other = os_dispatch.candidate(name, ti, opts)
    if not (win or other):
        return None
    with opener() as f:
        head = f.read(HEAD)
    kind = detect(name, head, size) if win else None
    from ..remote import derived as _remote   # remote-access: remote.* derived from event logs, LNK, Prefetch ...
    if not kind:
        r = os_dispatch.run(opener, name, size, ti, opts, head) if other else None
        _remote.augment(r, _base(name), getattr(opts, "logical_path", None) or "")
        return r
    limit = int(getattr(opts, "max_artifacts", 200_000) or 200_000)
    max_text = int(getattr(opts, "max_text_chars", 5_000_000) or 5_000_000)
    r = _dispatch(kind, opener, _base(name), size, limit, max_text, opts)
    if r is None:
        return None
    _remote.augment(r, _base(name), getattr(opts, "logical_path", None) or "")
    m = r.setdefault("meta", {})
    m.setdefault("windows_artifact", kind)
    m.setdefault("support_level", "full")
    m.setdefault("support_note", "Windows artifact parsed by the Windows artifact parsers (records stored as "
                                 "artifacts; times in UTC unless labelled local).")
    return r


def _dispatch(kind: str, opener, name: str, size: int, limit: int, max_text: int, opts) -> Optional[dict]:
    if kind == "registry":
        from . import registry
        if size and size > MAX_HIVE:
            return None
        with opener() as f:
            data = f.read(MAX_HIVE)
        return registry.parse(data, name, limit)
    if kind == "evtx":
        from . import evtx
        return evtx.parse(opener, name, opts)
    if kind == "lnk":
        from . import lnk
        with opener() as f:
            data = f.read(16 * 1024 * 1024)
        return lnk.lnk_result(data, name, limit)
    if kind == "jumplist_auto":
        from . import lnk
        return lnk.automatic(opener, name, limit)
    if kind == "jumplist_custom":
        from . import lnk
        return lnk.custom(opener, name, limit)
    from . import fileart
    if kind == "prefetch":
        return fileart.prefetch(opener, name, limit)
    if kind == "srum":
        return fileart.srum(opener, name, limit)
    if kind == "recycle_i":
        with opener() as f:
            return fileart.recycle_i(f.read(65536), name)
    if kind == "info2":
        with opener() as f:
            return fileart.recycle_info2(f.read(64 * 1024 * 1024), name, limit)
    if kind == "usn":
        return fileart.usn(opener, name, size, limit, max_text)
    if kind == "logfile":
        from . import ntfs_history
        try:
            return ntfs_history.logfile(opener, name, size, limit)
        except Exception:  # noqa: BLE001 - fall back to the page summary
            return fileart.logfile(opener, name, size)
    if kind == "evtx_chunk":
        return _evtx_chunk(opener, name, opts)
    return None


def _evtx_chunk(opener, name: str, opts) -> Optional[dict]:
    """Orphan EVTX chunk (carved): libevtx needs a file header, so an in-memory 4 KiB header is placed in front of
    the UNCHANGED chunk bytes for parsing only (the item's content is not modified)."""
    import io
    import struct
    import zlib
    from . import evtx
    with opener() as f:
        chunk = f.read(65536)
    if len(chunk) < 65536:
        return None
    first, last = struct.unpack("<QQ", chunk[8:24])
    h = bytearray(4096)
    h[:8] = b"ElfFile\x00"
    struct.pack_into("<QQQIHHHH", h, 8, 0, 0, last + 1, 128, 1, 3, 4096, 1)
    struct.pack_into("<I", h, 124, zlib.crc32(bytes(h[:120])) & 0xFFFFFFFF)
    blob = bytes(h) + chunk
    r = evtx.parse(lambda: io.BytesIO(blob), name, opts)
    if r is not None:
        m = r.setdefault("meta", {})
        m["windows_artifact"] = "evtx_chunk"
        m["support_note"] = ("Orphan event-log chunk recovered by carving; parsed with a synthetic file header "
                             "(in memory only). Record numbers " + f"{first}-{last}.")
    return r
