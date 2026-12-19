"""Image containers: EWF (E01/Ex01/S01), raw/dd (single + split), VMDK, VHD/VHDX, QCOW.

All files are opened read-only ('rb' / libyal mode 'r'). Nothing in this module ever writes to evidence.
"""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from typing import Callable, Iterable

from . import ewf_sections
from .errors import (CorruptImageError, ImageError, ImageReadError, MissingSegmentError,
                     OperationCancelled, UnsupportedImageError)

HASH_CHUNK = 8 * 1024 * 1024

_EWF_SIGS = (b"EVF\x09\x0d\x0a\xff\x00", b"EVF2\x0d\x0a\x81\x00")
_LEF_SIGS = (b"LVF\x09\x0d\x0a\xff\x00", b"LEF2\x0d\x0a\x81\x00")


def _head(path: str, n: int = 512) -> bytes:
    with open(path, "rb") as f:
        return f.read(n)


def _tail(path: str, n: int = 512) -> bytes:
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - n))
        return f.read(n)


def detect_format(path: str) -> str:
    """Return 'ewf' | 'vmdk' | 'vhdi' | 'qcow' | 'array' | 'raw' by content signature (extension only for split
    raw)."""
    head = _head(path, 1024)
    if re.match(rb'\s*\{\s*"case_analyser_array"', head):   # multi-image array descriptor (image/arrays.py)
        return "array"
    if head.startswith(_EWF_SIGS):
        return "ewf"
    if head.startswith(_LEF_SIGS):
        raise UnsupportedImageError(
            f"{os.path.basename(path)} is an EnCase logical evidence file (L01/Lx01), not a disk image; "
            "it cannot be opened as a disk image", path=path)
    if head.startswith(b"KDMV") or head.startswith(b"COWD") or b"# Disk DescriptorFile" in head[:512]:
        return "vmdk"
    if head.startswith(b"vhdxfile") or head.startswith(b"conectix"):
        return "vhdi"
    if head.startswith(b"QFI\xfb"):
        return "qcow"
    if os.path.getsize(path) >= 512 and _tail(path, 512).startswith(b"conectix"):
        return "vhdi"  # fixed VHD: footer only
    return "raw"


# --------------------------------------------------------------------------- raw / split raw

_NUM_EXT = re.compile(r"^(.*)\.(\d{2,4})$")
_ALPHA_EXT = re.compile(r"^(.*)\.([a-z]{2})$", re.IGNORECASE)


def raw_segments(path: str) -> list[str]:
    """Segments of a (possibly split) raw image, starting from the given file.

    Recognised: ``name.001, .002 ...`` / ``.000, .001 ...`` (any 2-4 digit width) and ``name.aa, .ab ...``.
    A single file is a one-segment image."""
    m = _NUM_EXT.match(path)
    if m:
        base, num = m.group(1), m.group(2)
        width, n = len(num), int(num)
        if n >= 1:  # user picked a later segment: start at the first one that exists (.000 or .001)
            for first in (0, 1):
                cand = f"{base}.{first:0{width}d}"
                if os.path.exists(cand):
                    n = first
                    break
        segs = []
        while True:
            cand = f"{base}.{n:0{width}d}"
            if not os.path.exists(cand):
                break
            segs.append(cand)
            n += 1
        return segs or [path]
    m = _ALPHA_EXT.match(path)
    if m and m.group(2).lower() not in ("dd", "e0", "vhd") and os.path.exists(f"{m.group(1)}.{_alpha_next(m.group(2))}"):
        base, suf = m.group(1), m.group(2)
        first = "aa" if suf.islower() else "AA"
        cur = first if os.path.exists(f"{base}.{first}") else suf
        segs = []
        while cur and os.path.exists(f"{base}.{cur}"):
            segs.append(f"{base}.{cur}")
            cur = _alpha_next(cur)
        return segs
    return [path]


def _alpha_next(s: str) -> str | None:
    a, b = s[0], s[1]
    lo = s.islower()
    z = "z" if lo else "Z"
    A = "a" if lo else "A"
    if b != z:
        return a + chr(ord(b) + 1)
    if a != z:
        return chr(ord(a) + 1) + A
    return None


class _RawBackend:
    format = "raw"

    def __init__(self, path: str):
        self.segments = raw_segments(path)
        self._files = []
        self._starts = []
        self._sizes = []
        off = 0
        for s in self.segments:
            f = open(s, "rb")  # read-only, never anything else
            f.seek(0, os.SEEK_END)
            sz = f.tell()
            self._files.append(f)
            self._starts.append(off)
            self._sizes.append(sz)
            off += sz
        self.size = off
        self._locks = [threading.Lock() for _ in self._files]

    def read(self, offset: int, size: int) -> bytes:
        out = []
        end = min(offset + size, self.size)
        pos = offset
        # binary search not needed for typical segment counts (<1000), but keep it linear-cheap
        i = 0
        while i < len(self._starts) and self._starts[i] + self._sizes[i] <= pos:
            i += 1
        while pos < end and i < len(self._files):
            seg_off = pos - self._starts[i]
            n = min(end - pos, self._sizes[i] - seg_off)
            with self._locks[i]:
                f = self._files[i]
                f.seek(seg_off)
                data = f.read(n)
            if len(data) != n:
                raise ImageReadError(
                    f"short read in segment {os.path.basename(self.segments[i])} at offset {seg_off} "
                    f"(media offset {pos}): got {len(data)} of {n} bytes", path=self.segments[i],
                    offset=pos, length=n, where="media")
            out.append(data)
            pos += n
            i += 1
        return b"".join(out)

    def acquisition(self) -> dict:
        return {}

    def close(self) -> None:
        for f in self._files:
            f.close()


# --------------------------------------------------------------------------- libyal-backed formats

class _LibyalBackend:
    """Shared read path for libyal image handles (thread-safe through one lock)."""

    format = ""
    handle = None

    def __init__(self):
        self._lock = threading.Lock()
        self._parents: list = []

    def read(self, offset: int, size: int) -> bytes:
        try:
            with self._lock:
                return self.handle.read_buffer_at_offset(size, offset)
        except (IOError, OSError) as e:
            raise ImageReadError(f"unable to read {size} bytes at media offset {offset}: {e}",
                                 path=self.segments[0], offset=offset, length=size, where="media") from e

    def close(self) -> None:
        for h in [self.handle, *self._parents]:
            try:
                h.close()
            except Exception:  # noqa: BLE001
                pass


def _need(mod: str):
    try:
        return __import__(mod)
    except ImportError as e:
        raise UnsupportedImageError(f"the Python module {mod} ({mod.replace('py', 'lib', 1)}-python) is not "
                                    "installed; this image format cannot be opened") from e


class _EwfBackend(_LibyalBackend):
    format = "ewf"

    def __init__(self, path: str):
        super().__init__()
        pyewf = _need("pyewf")
        first = path
        m = re.match(r"^(.*\.)([ELSelsx]x?)(\d\d|[A-Za-z][A-Za-z])$", path)
        if m and m.group(3) not in ("01",):  # given a later segment: try the first
            cand = m.group(1) + m.group(2) + "01"
            if os.path.exists(cand):
                first = cand
        try:
            self.segments = list(pyewf.glob(first))
        except (IOError, OSError) as e:
            raise MissingSegmentError(f"unable to find the EWF segment files for {first}: {e}", path=path) from e
        self.handle = pyewf.handle()
        try:
            self.handle.open(self.segments, "r")
        except (IOError, OSError) as e:
            msg = str(e)
            cls = MissingSegmentError if "segment" in msg.lower() else CorruptImageError
            raise cls(f"unable to open EWF image {os.path.basename(first)} ({len(self.segments)} segment file(s) "
                      f"found): {msg}", path=path) from e
        self.size = self.handle.get_media_size()

    def acquisition(self) -> dict:
        h = self.handle
        hv = {}
        try:
            hv = dict(h.get_header_values() or {})
        except Exception:  # noqa: BLE001
            pass
        hashes = {}
        try:
            hashes = {k.lower(): v.lower() for k, v in (h.get_hash_values() or {}).items() if v}
        except Exception:  # noqa: BLE001
            pass
        media_types = {0: "removable", 1: "fixed", 3: "optical", 0x0e: "logical", 0x10: "memory"}
        flags = getattr(h, "media_flags", 0) or 0
        acq = {
            "format": "ewf",
            "md5": hashes.get("md5"), "sha1": hashes.get("sha1"), "sha256": hashes.get("sha256"),
            "case_number": hv.get("case_number"), "evidence_number": hv.get("evidence_number"),
            "description": hv.get("description"), "examiner": hv.get("examiner_name"), "notes": hv.get("notes"),
            "acquisition_date": hv.get("acquiry_date"), "system_date": hv.get("system_date"),
            "acquisition_software": hv.get("acquiry_software"),
            "acquisition_software_version": hv.get("acquiry_software_version"),
            "acquisition_os": hv.get("acquiry_operating_system"),
            "model": hv.get("model"), "serial_number": hv.get("serial_number"),
            "device_label": hv.get("device_label"),
            "media_type": media_types.get(getattr(h, "media_type", None), str(getattr(h, "media_type", ""))),
            "media_flags": {"physical": bool(flags & 0x02), "fastbloc": bool(flags & 0x04),
                            "tableau": bool(flags & 0x08)},
            "media_size": self.size,
            "sector_size": h.get_bytes_per_sector(),
            "number_of_sectors": h.get_number_of_sectors(),
            "chunk_size": h.get_chunk_size(),
            "error_granularity": h.get_error_granularity(),
            "compression_method": h.get_compression_method(),
            "segment_count": len(self.segments),
            "header_values": hv,
            "stored_hashes": hashes,
        }
        extra = ewf_sections.scan(self.segments, acq["sector_size"] or 512)
        acq.update(extra)  # error_ranges, sessions, ewf_variant, (+ notes about what could not be parsed)
        if not acq.get("sha1") and extra.get("digest_sha1"):
            acq["sha1"] = extra["digest_sha1"]
        return acq


class _VmdkBackend(_LibyalBackend):
    format = "vmdk"

    def __init__(self, path: str):
        super().__init__()
        pyvmdk = _need("pyvmdk")
        self.handle = pyvmdk.handle()
        try:
            self.handle.open(path, "r")
        except (IOError, OSError) as e:
            raise CorruptImageError(f"unable to open VMDK {os.path.basename(path)}: {e}", path=path) from e
        self.segments = [path]
        d = os.path.dirname(os.path.abspath(path))
        for i in range(self.handle.get_number_of_extents()):
            fn = self.handle.get_extent_descriptor(i).filename
            if fn:
                p = os.path.join(d, os.path.basename(fn.replace("\\", "/")))
                if os.path.abspath(p) != os.path.abspath(path):
                    if not os.path.exists(p):
                        raise MissingSegmentError(f"VMDK extent file {fn} referenced by {os.path.basename(path)} "
                                                  "is missing", path=path)
                    if p not in self.segments:
                        self.segments.append(p)
        try:
            self.handle.open_extent_data_files()
        except (IOError, OSError) as e:
            raise MissingSegmentError(f"unable to open VMDK extent data files: {e}", path=path) from e
        parent = self.handle.parent_filename
        if parent:
            pp = os.path.join(d, os.path.basename(parent.replace("\\", "/")))
            if not os.path.exists(pp):
                raise MissingSegmentError(f"differencing VMDK needs its parent image {parent}, which is missing",
                                          path=path)
            ph = pyvmdk.handle()
            ph.open(pp, "r")
            ph.open_extent_data_files()
            self.handle.set_parent(ph)
            self._parents.append(ph)
            self.segments.append(pp)
        self.size = self.handle.get_media_size()

    def acquisition(self) -> dict:
        return {"format": "vmdk", "media_size": self.size, "disk_type": self.handle.disk_type,
                "content_identifier": self.handle.content_identifier, "segment_count": len(self.segments)}


class _VhdiBackend(_LibyalBackend):
    format = "vhdi"

    def __init__(self, path: str):
        super().__init__()
        pyvhdi = _need("pyvhdi")
        self.segments = [path]
        self.handle = self._open(pyvhdi, path)
        h = self.handle
        depth = 0
        while h.parent_identifier and depth < 16:  # differencing disk
            pname = h.parent_filename or ""
            cand = os.path.join(os.path.dirname(os.path.abspath(self.segments[-1])),
                                os.path.basename(pname.replace("\\", "/")))
            if not pname or not os.path.exists(cand):
                raise MissingSegmentError(f"differencing VHD needs its parent image {pname or '(unnamed)'}, "
                                          "which is missing", path=path)
            ph = self._open(pyvhdi, cand)
            h.set_parent(ph)
            self._parents.append(ph)
            self.segments.append(cand)
            h = ph
            depth += 1
        self.size = self.handle.get_media_size()

    @staticmethod
    def _open(pyvhdi, p):
        f = pyvhdi.file()
        try:
            f.open(p, "r")
        except (IOError, OSError) as e:
            raise CorruptImageError(f"unable to open VHD/VHDX {os.path.basename(p)}: {e}", path=p) from e
        return f

    def acquisition(self) -> dict:
        h = self.handle
        types = {2: "fixed", 3: "dynamic", 4: "differencing"}
        return {"format": "vhdi", "format_version": h.format_version, "media_size": self.size,
                "disk_type": types.get(h.disk_type, h.disk_type), "sector_size": h.bytes_per_sector,
                "identifier": str(h.identifier) if h.identifier else None, "segment_count": len(self.segments)}


class _QcowBackend(_LibyalBackend):
    format = "qcow"

    def __init__(self, path: str, passwords: Iterable[str] = ()):
        super().__init__()
        pyqcow = _need("pyqcow")
        self.segments = [path]
        self.handle = pyqcow.file()
        try:
            self.handle.open(path, "r")
        except (IOError, OSError) as e:
            raise CorruptImageError(f"unable to open QCOW {os.path.basename(path)}: {e}", path=path) from e
        bf = self.handle.backing_filename
        if bf:
            if isinstance(bf, bytes):
                bf = bf.decode("utf-8", "replace")
            cand = os.path.join(os.path.dirname(os.path.abspath(path)), os.path.basename(bf))
            if not os.path.exists(cand):
                raise MissingSegmentError(f"QCOW image has a backing file {bf}, which is missing", path=path)
            ph = pyqcow.file()
            ph.open(cand, "r")
            self.handle.set_parent(ph)
            self._parents.append(ph)
            self.segments.append(cand)
        self.size = self.handle.get_media_size()

    def acquisition(self) -> dict:
        return {"format": "qcow", "media_size": self.size, "segment_count": len(self.segments)}


# --------------------------------------------------------------------------- public Image

class Image:
    """An opened disk image. Use :func:`analyser.image.open_image`."""

    def __init__(self, path: str, *, passwords: Iterable[str] = (), bitlocker_keys: Iterable[str] = ()):
        if not os.path.isfile(path):
            raise ImageError(f"image file not found: {path}", path=path)
        self.path = os.path.abspath(path)
        self.passwords = [p for p in passwords if p]
        self.bitlocker_keys = [k for k in bitlocker_keys if k]
        fmt = detect_format(self.path)
        backend = {"ewf": _EwfBackend, "vmdk": _VmdkBackend, "vhdi": _VhdiBackend, "raw": _RawBackend}.get(fmt)
        if fmt == "array":    # several member images assembled as one evidence (analyser/image/arrays.py)
            from .arrays import ArrayBackend
            self._b = ArrayBackend(self.path, self.passwords, self.bitlocker_keys)
        else:
            self._b = _QcowBackend(self.path, self.passwords) if fmt == "qcow" else backend(self.path)
        self.format: str = fmt
        self.size: int = self._b.size
        self.segments: list[str] = [os.path.abspath(s) for s in self._b.segments]
        self.sector_size = 512
        self._volumes = {}
        chunk = None
        if fmt == "ewf":
            try:
                self.sector_size = self._b.handle.get_bytes_per_sector() or 512
                chunk = self._b.handle.get_chunk_size()
            except Exception:  # noqa: BLE001
                pass
        # compressed / block-mapped formats: decoded-block LRU cache + read-ahead (image/blockcache.py);
        # raw images rely on the OS page cache
        self._cache = None
        if fmt in ("ewf", "vmdk", "vhdi", "qcow"):
            from .blockcache import BlockCache, block_size_for
            c = BlockCache(lambda o, n: self._b.read(o, n), self.size, block=block_size_for(chunk))
            self._cache = c if c.enabled else None

    # Source protocol
    def read_at(self, offset: int, size: int) -> bytes:
        return self.read(offset, size)

    def read(self, offset: int, size: int) -> bytes:
        """Read ``size`` bytes at media ``offset``. Short only at end of media. Thread-safe."""
        if offset < 0 or size < 0:
            raise ValueError("offset and size must be >= 0")
        if offset >= self.size or size == 0:
            return b""
        size = min(size, self.size - offset)
        if self._cache is not None:
            return self._cache.read(offset, size)
        return self._b.read(offset, size)

    def read_uncached(self, offset: int, size: int) -> bytes:
        """Like :meth:`read` but straight from the format library (error isolation, verification)."""
        if offset < 0 or size < 0:
            raise ValueError("offset and size must be >= 0")
        if offset >= self.size or size == 0:
            return b""
        return self._b.read(offset, min(size, self.size - offset))

    def acquisition(self) -> dict:
        """Normalised acquisition metadata recorded in the image ({} for raw)."""
        return self._b.acquisition()

    def hash_stream(self, algos: Iterable[str] = ("md5", "sha1", "sha256"),
                    progress: Callable[[int, int], None] | None = None,
                    cancel: Callable[[], bool] | threading.Event | None = None,
                    chunk_size: int = HASH_CHUNK) -> dict:
        """Hash the full media. Unreadable chunks are zero-filled (as acquisition tools do) and listed in
        ``read_errors``; the result is then flagged ``complete=False``. Raises OperationCancelled on cancel."""
        algos = [a.lower().replace("-", "") for a in algos]
        hs = {a: hashlib.new(a) for a in algos}
        is_cancelled = (cancel.is_set if isinstance(cancel, threading.Event) else cancel) or (lambda: False)
        done, last, t0 = 0, 0.0, time.monotonic()
        errors: list[dict] = []

        def read_chunk(off: int) -> bytes:
            n = min(chunk_size, self.size - off)
            try:
                data = self.read(off, n)
            except ImageReadError as e:
                data = self._read_zero_fill(off, n, errors, e)
            if len(data) != n:
                errors.append({"offset": off + len(data), "length": n - len(data), "error": "short read"})
                data = data + b"\0" * (n - len(data))
            return data

        # hashlib releases the GIL for large buffers: hash each algorithm in its own thread and read ahead
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=len(hs) + 1) as pool:
            nxt = pool.submit(read_chunk, 0) if self.size else None
            while nxt is not None:
                if is_cancelled():
                    nxt.cancel()
                    raise OperationCancelled(f"hashing cancelled at offset {done} of {self.size}", path=self.path,
                                             offset=done)
                data = nxt.result()
                after = done + len(data)
                nxt = pool.submit(read_chunk, after) if after < self.size else None
                futs = [pool.submit(h.update, data) for h in hs.values()]
                for f in futs:
                    f.result()
                done = after
                now = time.monotonic()
                if progress and (now - last >= 0.25 or done >= self.size):
                    last = now
                    progress(done, self.size)
        errors.sort(key=lambda e: e["offset"])
        merged: list[dict] = []
        for e in errors:   # coalesce adjacent ranges for the report
            if merged and merged[-1]["offset"] + merged[-1]["length"] == e["offset"]:
                merged[-1]["length"] += e["length"]
            else:
                merged.append(dict(e, error=str(e["error"]).split(". ")[0][:300]))
        errors = merged
        res = {a: h.hexdigest() for a, h in hs.items()}
        res.update({"bytes": done, "seconds": round(time.monotonic() - t0, 3), "read_errors": errors,
                    "complete": not errors})
        return res

    def _read_zero_fill(self, off: int, n: int, errors: list, first_err: Exception) -> bytes:
        """Re-read a failed chunk sector by sector, zero-filling unreadable sectors."""
        ss = self.sector_size or 512
        out = bytearray()
        pos = off
        run_start = None
        while pos < off + n:
            k = min(ss, off + n - pos)
            try:
                out += self.read_uncached(pos, k)
                if run_start is not None:
                    errors.append({"offset": run_start, "length": pos - run_start, "error": str(first_err)})
                    run_start = None
            except ImageReadError:
                out += b"\0" * k
                if run_start is None:
                    run_start = pos
            pos += k
        if run_start is not None:
            errors.append({"offset": run_start, "length": pos - run_start, "error": str(first_err)})
        return bytes(out)

    def volumes(self, include_vss: bool = False):
        """Partitions / volumes (see :mod:`analyser.image.volumes`). Cached per ``include_vss``."""
        from .volumes import discover_volumes
        key = bool(include_vss)
        if key not in self._volumes:
            self._volumes[key] = discover_volumes(self, include_vss=include_vss)
        return self._volumes[key]

    def volume(self, volume_id: str, include_vss: bool | None = None):
        if include_vss is None:
            include_vss = volume_id.startswith("vss")
        for v in self.volumes(include_vss=include_vss):
            if v.id == volume_id:
                return v
        raise ImageError(f"volume {volume_id} not found in {os.path.basename(self.path)}", path=self.path)

    def close(self) -> None:
        for vols in self._volumes.values():
            for v in vols:
                v.close()
        self._volumes.clear()
        if self._cache is not None:
            self._cache.clear()
        self._b.close()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    def __repr__(self) -> str:
        return f"<Image {self.format} {os.path.basename(self.path)} {self.size} bytes, {len(self.segments)} seg>"
