"""File-system layer: common FileEntry / FileSystem types and the dispatcher.

Backends: NTFS (libfsntfs), FAT12/16/32 + exFAT (own parser, read-only), ext2/3/4 (libfsext),
HFS+ (libfshfs), APFS (libfsapfs, experimental).
"""
from __future__ import annotations

import posixpath
import threading
from typing import BinaryIO, Iterator

from ..errors import UnsupportedImageError

ORPHAN_DIR = "[Orphaned files]"
TIME_KEYS = ("created", "modified", "accessed", "changed", "fn_created", "fn_modified", "fn_accessed", "fn_changed")
ID_KEYS = ("mft_entry", "mft_sequence", "inode", "parent_ref")


def empty_times() -> dict:
    return dict.fromkeys(TIME_KEYS)


class FileEntry:
    """One file / directory / deleted entry. Lightweight; safe to drop after use (walk() streams these).

    ``path`` is absolute inside the volume ('/Users/Ravi/x.docx'), unique within one walk (deleted entries whose
    name collides with another entry get a ' (deleted #<id>)' suffix in ``path``; ``name`` stays original).
    """

    __slots__ = ("path", "name", "is_dir", "size", "allocated", "deleted", "times", "ids", "attributes",
                 "owner_sid", "streams", "resident", "orphan", "virtual", "link_target", "note", "extra",
                 "_fs", "_key")

    def __init__(self, fs: "FileSystem", key: dict, path: str, name: str, *, is_dir: bool, size: int,
                 allocated: bool = True, deleted: bool = False, times: dict | None = None, ids: dict | None = None,
                 attributes: int | None = None, owner_sid: str | None = None, streams: list[str] | None = None,
                 resident: bool = False, orphan: bool = False, virtual: bool = False, link_target: str | None = None,
                 note: str | None = None, extra: dict | None = None):
        self._fs = fs
        self._key = key
        self.path = path
        self.name = name
        self.is_dir = is_dir
        self.size = size
        self.allocated = allocated
        self.deleted = deleted
        self.times = times or empty_times()
        self.ids = ids or dict.fromkeys(ID_KEYS)
        self.attributes = attributes
        self.owner_sid = owner_sid
        self.streams = streams or []
        self.resident = resident
        self.orphan = orphan
        self.virtual = virtual
        self.link_target = link_target
        self.note = note           # e.g. "deleted: content recovered assuming contiguous clusters"
        self.extra = extra or {}   # fs-specific extras (mode, uid, gid, dos_name, ...)

    @property
    def fs_type(self) -> str:
        return self._fs.fs_type

    @property
    def volume_id(self) -> str:
        return self._fs.volume.id

    @property
    def locator(self) -> dict:
        return self.locator_for(None)

    def locator_for(self, stream: str | None) -> dict:
        """Picklable / JSON-able handle for :func:`analyser.image.open_locator` (no secrets inside)."""
        return {"v": 1, "image": self._fs.volume.image.path, "volume": self._fs.volume.id, "fs": self._fs.fs_type,
                "key": dict(self._key), "path": self.path, "stream": stream}

    def open(self, stream: str | None = None) -> BinaryIO:
        """Read-only seekable stream of the default data (or the named stream / ADS)."""
        if self.virtual:
            raise UnsupportedImageError(f"{self.path} is a virtual folder and has no content")
        return self._fs.open_key(self._key, stream)

    def to_dict(self) -> dict:
        return {"path": self.path, "name": self.name, "is_dir": self.is_dir, "size": self.size,
                "allocated": self.allocated, "deleted": self.deleted, "times": dict(self.times), "ids": dict(self.ids),
                "attributes": self.attributes, "owner_sid": self.owner_sid, "streams": list(self.streams),
                "resident": self.resident, "orphan": self.orphan, "virtual": self.virtual,
                "link_target": self.link_target, "note": self.note, "extra": dict(self.extra)}

    def __repr__(self) -> str:
        flag = " deleted" if self.deleted else ""
        return f"<FileEntry {self.path} {'dir' if self.is_dir else self.size}{flag}>"


class FileSystem:
    """Base class. Subclasses implement walk(), open_key(), unallocated_ranges()."""

    fs_type = ""
    experimental = False

    def __init__(self, volume):
        self.volume = volume
        self.lock = threading.RLock()   # libyal handles are not thread-safe
        self.info: dict = {}

    def walk(self, include_deleted: bool = True) -> Iterator[FileEntry]:
        raise NotImplementedError

    def open_key(self, key: dict, stream: str | None = None) -> BinaryIO:
        raise NotImplementedError

    def unallocated_ranges(self) -> Iterator[tuple[int, int]]:
        """(offset, length) byte ranges of unallocated space, relative to the start of the volume content
        (decrypted content for BitLocker/LUKS; read them with ``volume.read``; add ``volume.offset`` for a media
        offset on unencrypted partitions)."""
        return iter(())

    def close(self) -> None:
        pass

    # ------------------------------------------------------------------ file slack (carving engine)
    def entry_slack(self, fe: FileEntry) -> list[tuple[int, int]]:
        """Volume byte ranges of the slack of one allocated file: bytes between the logical end of its default data
        and the end of its last allocated cluster / block (plus allocated clusters past the logical end). Backends
        that know their block maps override this; [] = unknown (resident / compressed / no block map)."""
        return []

    def slack_ranges(self, cancel=None) -> Iterator[tuple[int, int, str]]:
        """(offset, length, owning file path) of the file slack of every allocated file (default data stream only),
        in walk order. Read-only; volume-relative offsets like :meth:`unallocated_ranges`."""
        n = 0
        for fe in self.walk(include_deleted=False):
            n += 1
            if cancel is not None and n % 1024 == 0 and cancel():
                return
            if fe.is_dir or fe.virtual or not fe.size or fe.link_target or not fe.allocated:
                continue
            try:
                runs = self.entry_slack(fe)
            except Exception:  # noqa: BLE001 - one unreadable entry never stops the listing
                continue
            for off, ln in runs:
                if ln > 0:
                    yield int(off), int(ln), fe.path

    def file_data_runs(self, cancel=None) -> Iterator[tuple[int, int]]:
        """Volume byte ranges holding the LOGICAL data of allocated files (slack excluded), unsorted. Used by
        whole-volume carving to skip signatures inside allocated files. Backends without block maps yield nothing."""
        return iter(())

    # helpers
    @staticmethod
    def join(parent: str, name: str) -> str:
        return posixpath.join(parent, name) if parent != "/" else "/" + name

    def orphan_dir_entry(self) -> FileEntry:
        return FileEntry(self, {"virtual": True}, "/" + ORPHAN_DIR, ORPHAN_DIR, is_dir=True, size=0,
                         allocated=False, deleted=False, virtual=True,
                         note="virtual folder: deleted entries whose parent folder could not be resolved")


def free_runs(bits: bytes, nunits: int, used_is_one: bool = True, msb_first: bool = False,
              base: int = 0) -> Iterator[tuple[int, int]]:
    """(start_unit, count) runs of free units in an allocation bitmap (LSB-first unless msb_first)."""
    start = None
    full_used, full_free = (0xFF, 0x00) if used_is_one else (0x00, 0xFF)
    nunits = min(nunits, len(bits) * 8)
    for bi in range((nunits + 7) // 8):
        byte = bits[bi]
        b0 = bi * 8
        if b0 + 8 <= nunits:
            if byte == full_used:
                if start is not None:
                    yield base + start, b0 - start
                    start = None
                continue
            if byte == full_free:
                if start is None:
                    start = b0
                continue
        for j in range(min(8, nunits - b0)):
            bit = (byte >> (7 - j)) & 1 if msb_first else (byte >> j) & 1
            free = (bit == 0) if used_is_one else (bit == 1)
            if free:
                if start is None:
                    start = b0 + j
            elif start is not None:
                yield base + start, b0 + j - start
                start = None
    if start is not None:
        yield base + start, nunits - start


def merge_runs(runs: Iterator[tuple[int, int]]) -> Iterator[tuple[int, int]]:
    cur = None
    for s, n in runs:
        if n <= 0:
            continue
        if cur and cur[0] + cur[1] == s:
            cur = (cur[0], cur[1] + n)
        else:
            if cur:
                yield cur
            cur = (s, n)
    if cur:
        yield cur


def open_filesystem(volume) -> FileSystem | None:
    t = volume.fs_type
    if t == "ntfs":
        from .ntfs import NtfsFileSystem
        return NtfsFileSystem(volume)
    if t in ("fat", "exfat"):
        from .fat import open_fat
        return open_fat(volume)
    if t == "ext":
        from .ext import ExtFileSystem
        return ExtFileSystem(volume)
    if t == "hfs":
        from .hfs import HfsFileSystem
        return HfsFileSystem(volume)
    if t == "apfs":
        from .apfs import ApfsFileSystem
        return ApfsFileSystem(volume)
    if t == "f2fs":
        from .f2fs import F2fsFileSystem
        return F2fsFileSystem(volume)
    return None


def extent_slack(extents, logical_size: int, cap: int = 16 << 20) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Split ``extents`` [(volume offset, length, flags)] (logical order; flags & 1 = sparse) at ``logical_size``:
    returns (data runs, slack runs) in volume bytes. Slack = allocated bytes past the logical end (capped)."""
    data, slack = [], []
    lpos = 0
    left = cap
    for off, ln, flags in extents:
        sparse = bool(flags & 1)
        if lpos >= logical_size:
            if not sparse and left > 0:
                k = min(ln, left)
                slack.append((off, k))
                left -= k
        elif lpos + ln > logical_size:
            k = logical_size - lpos
            if not sparse:
                data.append((off, k))
                if left > 0:
                    s = min(ln - k, left)
                    slack.append((off + k, s))
                    left -= s
        elif not sparse:
            data.append((off, ln))
        lpos += ln
    return data, [(o, n) for o, n in slack if n > 0]
