"""Read-only forensic disk-image access (contract: docs/IMAGES.md).

    from analyser.image import open_image, ImageError
    img = open_image("disk.E01", bitlocker_keys=["123456-..."])
    for vol in img.volumes():
        fs = vol.open_fs()
        if fs:
            for entry in fs.walk():
                ...

Guarantees: evidence files are only ever opened read-only; nothing is mounted; every failure raises an
:class:`ImageError` subclass whose message names the image / volume and, for read failures, the offset.
Volumes and file systems are cached per Image; libyal handles are serialised with locks (thread-safe).
Worker processes reopen entries from ``entry.locator`` with :func:`open_locator` (per-process handle cache).
"""
from __future__ import annotations

import os
import threading
from collections import OrderedDict
from typing import BinaryIO, Iterable

from .container import Image, detect_format, raw_segments
from .errors import (CorruptImageError, ImageError, ImageReadError, MissingSegmentError, OperationCancelled,
                     UnsupportedImageError, VolumeLockedError)
from .filesystems import ORPHAN_DIR, FileEntry, FileSystem
from .volumes import Volume

__all__ = ["open_image", "open_locator", "capabilities", "Image", "Volume", "FileSystem", "FileEntry",
           "ImageError", "UnsupportedImageError", "CorruptImageError", "MissingSegmentError", "ImageReadError",
           "VolumeLockedError", "OperationCancelled", "ORPHAN_DIR", "detect_format", "raw_segments",
           "IMAGE_EXTENSIONS", "set_default_keys"]

#: extensions offered by file pickers / probing (detection itself is by signature)
IMAGE_EXTENSIONS = (".e01", ".ex01", ".s01", ".dd", ".raw", ".img", ".001", ".000", ".aa", ".bin", ".vmdk",
                    ".vhd", ".vhdx", ".qcow2", ".qcow", ".dmg", ".caarray")   # .caarray: multi-image array (arrays.py)


def open_image(path_or_first_segment: str, *, passwords: Iterable[str] = (),
               bitlocker_keys: Iterable[str] = ()) -> Image:
    """Open a disk image read-only. ``bitlocker_keys``: recovery passwords (48 digits with dashes), passwords
    or paths to .BEK startup-key files; ``passwords`` are also tried for BitLocker / LUKS / FileVault."""
    return Image(path_or_first_segment, passwords=passwords, bitlocker_keys=bitlocker_keys)


# ----------------------------------------------------------------------------- locators (worker processes)

_cache_lock = threading.Lock()
_image_cache: "OrderedDict[tuple, Image]" = OrderedDict()
_default_keys: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {}
_MAX_CACHED_IMAGES = 4


def set_default_keys(image_path: str, *, passwords: Iterable[str] = (), bitlocker_keys: Iterable[str] = ()) -> None:
    """Register keys for an image in this process so ``open_locator`` can unlock encrypted volumes without the
    secrets being stored in locators."""
    _default_keys[os.path.abspath(image_path)] = (tuple(passwords), tuple(bitlocker_keys))


def _cached_image(path: str, passwords: tuple, keys: tuple) -> Image:
    k = (os.path.abspath(path), passwords, keys)
    with _cache_lock:
        img = _image_cache.get(k)
        if img is not None:
            _image_cache.move_to_end(k)
            return img
        img = open_image(path, passwords=passwords, bitlocker_keys=keys)
        _image_cache[k] = img
        while len(_image_cache) > _MAX_CACHED_IMAGES:
            _, old = _image_cache.popitem(last=False)
            try:
                old.close()
            except Exception:  # noqa: BLE001
                pass
        return img


def open_locator(locator: dict, *, passwords: Iterable[str] = (), bitlocker_keys: Iterable[str] = ()) -> BinaryIO:
    """Reopen an entry's content from ``entry.locator`` (dict) in any process. Handles are cached per process."""
    path = locator["image"]
    dp, dk = _default_keys.get(os.path.abspath(path), ((), ()))
    img = _cached_image(path, tuple(passwords) or dp, tuple(bitlocker_keys) or dk)
    vol = img.volume(locator["volume"])
    if vol.encrypted and not vol.unlocked:
        raise VolumeLockedError(vol.error or f"volume {vol.id} is locked", path=path, where=vol.id)
    fs = vol.open_fs()
    if fs is None:
        raise UnsupportedImageError(f"volume {vol.id} has no readable file system", path=path, where=vol.id)
    if locator.get("fs") and fs.fs_type != locator["fs"]:
        raise CorruptImageError(f"locator expects a {locator['fs']} file system on {vol.id}, found {fs.fs_type}",
                                path=path, where=vol.id)
    return fs.open_key(locator["key"], locator.get("stream"))


def close_cached() -> None:
    with _cache_lock:
        while _image_cache:
            _, img = _image_cache.popitem()
            img.close()


# ----------------------------------------------------------------------------- capability report

_LIBS = [("ewf", "pyewf", "libewf-python"), ("vmdk", "pyvmdk", "libvmdk-python"), ("vhdi", "pyvhdi", "libvhdi-python"),
         ("qcow", "pyqcow", "libqcow-python"), ("vss", "pyvshadow", "libvshadow-python"),
         ("bitlocker", "pybde", "libbde-python"), ("luks", "pyluksde", "libluksde-python"),
         ("ntfs", "pyfsntfs", "libfsntfs-python"), ("ext", "pyfsext", "libfsext-python"),
         ("hfs", "pyfshfs", "libfshfs-python"), ("apfs", "pyfsapfs", "libfsapfs-python")]


def capabilities() -> dict:
    """What this installation can open (for /api/system and the UI)."""
    out = {"raw": {"available": True, "library": "built-in", "maturity": "stable"},
           "mbr": {"available": True, "library": "built-in", "maturity": "stable"},
           "gpt": {"available": True, "library": "built-in", "maturity": "stable"},
           "fat": {"available": True, "library": "built-in", "maturity": "stable"},
           "exfat": {"available": True, "library": "built-in", "maturity": "beta"},
           "f2fs": {"available": True, "library": "built-in", "maturity": "experimental"},
           "apfs_snapshots": {"available": True, "library": "built-in", "maturity": "experimental"},
           # volume systems (analyser/image/volsys.py; docs/validation/volume-systems.md)
           "md_raid": {"available": True, "library": "built-in", "maturity": "beta"},
           "lvm": {"available": True, "library": "built-in", "maturity": "beta"},
           "ldm": {"available": True, "library": "built-in", "maturity": "experimental"},
           "storage_spaces": {"available": True, "library": "built-in (detection only)", "maturity": "experimental"},
           "hardware_raid": {"available": True, "library": "built-in", "maturity": "beta"},
           "veracrypt": {"available": True, "library": "built-in + cryptography", "maturity": "experimental"}}
    maturity = {"apfs": "experimental", "hfs": "beta", "luks": "beta", "vss": "beta"}
    for key, mod, dist in _LIBS:
        try:
            m = __import__(mod)
            out[key] = {"available": True, "library": dist, "version": m.get_version(),
                        "maturity": maturity.get(key, "stable")}
        except ImportError:
            out[key] = {"available": False, "library": dist, "maturity": maturity.get(key, "stable")}
    return out
