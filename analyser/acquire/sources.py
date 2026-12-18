"""Acquisition sources, all opened READ-ONLY.

* ``DeviceSource``  - a physical disk or a logical volume: Windows ``\\\\.\\PhysicalDriveN`` / ``\\\\.\\C:``
  (CreateFileW with GENERIC_READ only), Linux ``/dev/sdX`` / ``/dev/nvme0n1`` / ``/dev/sdX1``, macOS
  ``/dev/diskN`` (read through ``/dev/rdiskN``). ``os.open(..., O_RDONLY)`` - never a write mode.
* ``FileSource``    - a regular file treated as a device (raw / dd image, VM flat disk, a test "device").
* ``ImageSource``   - an existing image opened with the image engine (E01/Ex01/S01, raw split, VMDK, VHD/X, QCOW)
  for conversion (E01 -> raw, raw -> E01, ...).

``read(offset, length)`` returns exactly ``length`` bytes or raises ``OSError``; it never returns a short buffer
except at the end of the source. Reads from devices are aligned to the sector size by the engine.
"""
from __future__ import annotations

import os
import struct
import sys
import threading

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"


class SourceError(Exception):
    pass


class Source:
    kind = "file"          # device | volume | file | image
    path = ""
    size = 0
    sector_size = 512
    info: dict

    def read(self, offset: int, length: int) -> bytes:  # pragma: no cover - interface
        raise NotImplementedError

    def close(self) -> None:
        pass

    def describe(self) -> dict:
        d = {"kind": self.kind, "path": self.path, "size": self.size, "sector_size": self.sector_size}
        d.update(getattr(self, "info", {}) or {})
        return d


class _FdSource(Source):
    """Reads from an OS file descriptor opened read-only."""

    def __init__(self):
        self.fd = None
        self._lock = threading.Lock()
        self.info = {}

    def read(self, offset: int, length: int) -> bytes:
        if offset >= self.size:
            return b""
        length = min(length, self.size - offset)
        if hasattr(os, "pread"):
            out = os.pread(self.fd, length, offset)
        else:
            with self._lock:
                os.lseek(self.fd, offset, os.SEEK_SET)
                out = os.read(self.fd, length)
        if len(out) != length:
            # devices: a short read inside the media is an error, not the end of the data
            raise OSError(5, f"short read: {len(out)} of {length} bytes at offset {offset}")
        return out

    def close(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            finally:
                self.fd = None


class FileSource(_FdSource):
    kind = "file"

    def __init__(self, path: str, sector_size: int = 512):
        super().__init__()
        if not os.path.isfile(path):
            raise SourceError(f"not a file: {path}")
        self.path = os.path.abspath(path)
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        self.fd = os.open(self.path, flags)
        self.size = os.fstat(self.fd).st_size
        self.sector_size = sector_size
        self.info = {"source_type": "File (treated as a device)"}


# ------------------------------------------------------------------------------------------- devices
def _win_open_readonly(path: str) -> int:
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                wintypes.DWORD, wintypes.HANDLE]
    GENERIC_READ = 0x80000000
    FILE_SHARE_READ, FILE_SHARE_WRITE = 1, 2
    OPEN_EXISTING = 3
    h = k32.CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE, None, OPEN_EXISTING, 0, None)
    if h in (None, wintypes.HANDLE(-1).value) or h == -1:
        err = ctypes.get_last_error()
        if err == 5:
            raise PermissionError(13, "access denied - reading a disk or volume requires running Case Processor "
                                      "as Administrator (right-click > Run as administrator)", path)
        raise OSError(err, ctypes.FormatError(err).strip(), path)
    return msvcrt.open_osfhandle(h, os.O_RDONLY | os.O_BINARY)


def _win_ioctl(fd: int, code: int, out_size: int) -> bytes:
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = ctypes.create_string_buffer(out_size)
    ret = wintypes.DWORD()
    ok = k32.DeviceIoControl(wintypes.HANDLE(msvcrt.get_osfhandle(fd)), code, None, 0, buf, out_size,
                             ctypes.byref(ret), None)
    if not ok:
        err = ctypes.get_last_error()
        raise OSError(err, ctypes.FormatError(err).strip())
    return buf.raw[:ret.value]


IOCTL_DISK_GET_LENGTH_INFO = 0x0007405C
IOCTL_DISK_GET_DRIVE_GEOMETRY_EX = 0x000700A0


def _posix_ioctl_size(fd: int) -> tuple[int | None, int | None]:
    import fcntl
    if IS_MAC:
        DKIOCGETBLOCKSIZE, DKIOCGETBLOCKCOUNT = 0x40046418, 0x40086419
        bs = struct.unpack("<I", fcntl.ioctl(fd, DKIOCGETBLOCKSIZE, b"\0" * 4))[0]
        bc = struct.unpack("<Q", fcntl.ioctl(fd, DKIOCGETBLOCKCOUNT, b"\0" * 8))[0]
        return bs * bc, bs
    BLKSSZGET, BLKGETSIZE64 = 0x1268, 0x80081272
    try:
        ss = struct.unpack("i", fcntl.ioctl(fd, BLKSSZGET, b"\0" * 4))[0]
    except OSError:
        ss = None
    try:
        size = struct.unpack("Q", fcntl.ioctl(fd, BLKGETSIZE64, b"\0" * 8))[0]
    except OSError:
        size = None
    return size, ss


class DeviceSource(_FdSource):
    """A physical disk or logical volume, opened read-only."""

    def __init__(self, path: str, kind: str = "device", info: dict | None = None):
        super().__init__()
        self.kind = kind if kind in ("device", "volume") else "device"
        self.path = path
        self.info = dict(info or {})
        open_path = path
        if IS_WIN:
            self.fd = _win_open_readonly(path)
            raw = _win_ioctl(self.fd, IOCTL_DISK_GET_LENGTH_INFO, 8)
            self.size = struct.unpack("<q", raw[:8])[0]
            try:
                geo = _win_ioctl(self.fd, IOCTL_DISK_GET_DRIVE_GEOMETRY_EX, 256)
                self.sector_size = struct.unpack_from("<I", geo, 20)[0] or 512
            except OSError:
                self.sector_size = 512
        else:
            if IS_MAC and path.startswith("/dev/disk"):
                open_path = "/dev/r" + path[5:]       # raw (character) device: much faster, same data
            try:
                self.fd = os.open(open_path, os.O_RDONLY)
            except PermissionError as e:
                raise PermissionError(13, "permission denied - reading a disk requires root (sudo) or membership "
                                          "of the 'disk' group", path) from e
            size, ss = (None, None)
            try:
                size, ss = _posix_ioctl_size(self.fd)
            except (OSError, ImportError):
                pass
            if not size:
                size = os.lseek(self.fd, 0, os.SEEK_END)
            self.size = int(size)
            self.sector_size = int(ss or self.info.get("sector_size") or 512)
        self.info.setdefault("source_type", "Physical disk" if self.kind == "device" else "Logical volume")
        self.info["opened_as"] = open_path
        self.info["access"] = "read-only"


class ImageSource(Source):
    """An existing image (any format the image engine opens) - for conversion / re-acquisition."""
    kind = "image"

    def __init__(self, path: str):
        from analyser.image import open_image
        self.path = os.path.abspath(path)
        self.img = open_image(self.path)
        self.size = self.img.size
        acq = {}
        try:
            acq = self.img.acquisition() or {}
        except Exception:  # noqa: BLE001
            pass
        self.acq = acq
        self.sector_size = int(acq.get("sector_size") or getattr(self.img, "sector_size", 512) or 512)
        self.info = {"source_type": f"Image file ({getattr(self.img, 'format', 'image')})",
                     "image_format": getattr(self.img, "format", None),
                     "segments": list(getattr(self.img, "segments", []) or []),
                     "stored_hashes": {k: acq.get(k) for k in ("md5", "sha1", "sha256") if acq.get(k)},
                     "model": acq.get("model"), "serial": acq.get("serial_number")}

    def read(self, offset: int, length: int) -> bytes:
        if offset >= self.size:
            return b""
        length = min(length, self.size - offset)
        out = self.img.read_at(offset, length)
        if len(out) != length:
            raise OSError(5, f"short read from image at offset {offset}")
        return out

    def close(self) -> None:
        try:
            self.img.close()
        except Exception:  # noqa: BLE001
            pass


def open_source(kind: str, path: str, *, info: dict | None = None, sector_size: int | None = None) -> Source:
    kind = (kind or "").lower()
    if kind in ("device", "physical", "disk"):
        return DeviceSource(path, "device", info)
    if kind in ("volume", "logical_volume"):
        return DeviceSource(path, "volume", info)
    if kind == "image":
        return ImageSource(path)
    if kind == "file":
        return FileSource(path, sector_size or 512)
    raise SourceError(f"unknown source kind: {kind}")
