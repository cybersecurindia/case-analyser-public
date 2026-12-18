"""File carving from unallocated space (read-only) + SQLite deleted-record recovery.

    from analyser.image import open_image
    from analyser.image.carve import carve_volume
    vol = open_image("disk.E01").volumes()[0]
    rep = carve_volume(vol, options={"types": ["jpeg", "pdf"]}, workers=4, progress=cb, cancel=is_cancelled)
    for f in rep["files"]: f["offset"], f["length"], f["type"], f["validation"], f["sha256"]

Ranges come from ``FileSystem.unallocated_ranges()`` (volume-relative, decrypted content for BitLocker/LUKS), or
the whole volume when it has no readable file system. Carved data is contiguous from the header; carved files
never get an original name or path. Nothing is ever written to the image (all access goes through
``Volume.read``). Locators of carved files (``carved_locator``) reopen the bytes in any process
(:func:`open_carved`).
"""
from __future__ import annotations

import concurrent.futures as cf
import multiprocessing
import os
import time
from typing import Callable, Iterable

from ..errors import OperationCancelled
from . import carvers
from .reader import Reader
from .scanner import make_pieces, merge_results, normalise, scan_piece

__all__ = ["carve_volume", "carve_ranges", "carved_locator", "open_carved", "normalise", "carvers",
           "recover_sqlite_records"]


def recover_sqlite_records(data: bytes, **kw) -> dict:
    from .sqlite_recover import recover_records
    return recover_records(data, **kw)


def volume_ranges(volume) -> tuple[list[tuple[int, int]], str]:
    """(ranges, source) for a volume: unallocated runs of its file system, or the whole volume."""
    fs = None
    try:
        fs = volume.open_fs()
    except Exception:  # noqa: BLE001
        fs = None
    if fs is not None:
        try:
            return list(fs.unallocated_ranges()), "unallocated"
        except Exception:  # noqa: BLE001 - a FileSystem closed by an earlier walk stays cached on the Volume:
            if not hasattr(volume, "_fs"):          # reopen it once
                raise
            with getattr(volume, "_fs_lock"):
                volume._fs = None
            return list(volume.open_fs().unallocated_ranges()), "unallocated"
    if getattr(volume, "encrypted", None) and not getattr(volume, "unlocked", False):
        return [], "locked"
    return [(0, int(volume.size))], "whole volume (no readable file system)"


# --------------------------------------------------------------------------- worker side
_W_IMAGES: dict = {}


def _worker_volume(spec: dict):
    k = (spec["image"], tuple(spec.get("passwords") or ()), tuple(spec.get("bitlocker_keys") or ()))
    img = _W_IMAGES.get(k)
    if img is None:
        from .. import open_image
        img = open_image(spec["image"], passwords=k[1], bitlocker_keys=k[2])
        _W_IMAGES[k] = img
    return img.volume(spec["volume"], include_vss=str(spec["volume"]).startswith("vss"))


def _run_task(spec: dict) -> dict:
    vol = _worker_volume(spec)
    r = Reader(vol.read, vol.size)
    o = spec["opts"]
    out = []
    for start, hit_end, range_end in spec["pieces"]:
        out += scan_piece(r, start, hit_end, range_end, o)
    return {"results": out, "bytes": sum(h - s for s, h, _ in spec["pieces"]), "read": r.bytes_read}


# --------------------------------------------------------------------------- parent side
def carve_ranges(read_fn: Callable[[int, int], bytes], size: int, ranges: Iterable[tuple[int, int]],
                 options: dict | None = None, *, progress: Callable | None = None,
                 cancel: Callable[[], bool] | None = None, worker_spec: dict | None = None,
                 workers: int = 0) -> dict:
    """Carve the given (offset, length) ranges of a byte source. ``worker_spec`` = {"image", "volume",
    "passwords", "bitlocker_keys"} enables ``workers`` processes (each reopens the image read-only)."""
    o = normalise(options)
    ranges = [(int(a), int(b)) for a, b in ranges if b > 0]
    total = sum(b for _, b in ranges)
    tasks = make_pieces(ranges, o["chunk"])
    t0 = time.monotonic()
    results: list[dict] = []
    done = 0

    def tick():
        if progress:
            progress(done, total)
        if cancel and cancel():
            raise OperationCancelled("carving cancelled")

    if workers > 0 and worker_spec and len(tasks) > 1:
        ctx = multiprocessing.get_context("spawn")
        ex = cf.ProcessPoolExecutor(max_workers=min(workers, len(tasks)), mp_context=ctx)
        try:
            futs = {ex.submit(_run_task, {**worker_spec, "opts": o, "pieces": t}): t for t in tasks}
            pending = set(futs)
            while pending:
                fin, pending = cf.wait(pending, timeout=0.5, return_when=cf.FIRST_COMPLETED)
                for f in fin:
                    r = f.result()
                    results += r["results"]
                    done += r["bytes"]
                tick()
        except BaseException:
            ex.shutdown(wait=False, cancel_futures=True)
            for p in list((getattr(ex, "_processes", None) or {}).values()):
                try:
                    p.terminate()
                except Exception:  # noqa: BLE001
                    pass
            raise
        ex.shutdown(wait=True)
    else:
        reader = Reader(read_fn, size)
        for t in tasks:
            for start, hit_end, range_end in t:
                results += scan_piece(reader, start, hit_end, range_end, o, cancel=cancel)
                done += hit_end - start
                tick()
    dropped = [r for r in results if r.get("dropped")]
    files = merge_results(results)
    by_type: dict = {}
    for f in files:
        d = by_type.setdefault(f["type"], {"valid": 0, "partial": 0, "invalid": 0})
        d[f["validation"]] += 1
    return {"files": files, "stats": {"ranges": len(ranges), "bytes_scanned": total, "tasks": len(tasks),
                                      "found": len(files), "by_type": by_type,
                                      "invalid_dropped": len(dropped), "seconds": round(time.monotonic() - t0, 2),
                                      "options": {k: o[k] for k in ("types", "alignment", "keep_invalid")}}}


def carve_volume(volume, ranges: Iterable[tuple[int, int]] | None = None, options: dict | None = None, *,
                 workers: int = 0, passwords: Iterable[str] = (), bitlocker_keys: Iterable[str] = (),
                 progress: Callable | None = None, cancel: Callable[[], bool] | None = None) -> dict:
    src = "given ranges"
    if ranges is None:
        ranges, src = volume_ranges(volume)
    spec = None
    img = getattr(volume, "image", None)
    if workers > 0 and img is not None and getattr(img, "path", None):
        spec = {"image": img.path, "volume": volume.id, "passwords": list(passwords),
                "bitlocker_keys": list(bitlocker_keys)}
    rep = carve_ranges(volume.read, volume.size, ranges, options, progress=progress, cancel=cancel,
                       worker_spec=spec, workers=workers)
    rep["stats"]["source"] = src
    return rep


# --------------------------------------------------------------------------- carved locators
def carved_locator(image_path: str, volume_id: str, res: dict) -> dict:
    """JSON-able locator of a carved file (no secrets)."""
    return {"v": 1, "kind": "carved", "image": image_path, "volume": volume_id, "offset": int(res["offset"]),
            "length": int(res["length"]),
            "carve": {k: res.get(k) for k in ("type", "ext", "mime", "validation", "method", "detail", "sha256")}}


def open_carved(locator: dict, *, passwords: Iterable[str] = (), bitlocker_keys: Iterable[str] = ()):
    """Read-only seekable stream over a carved file (any process; image handles cached per process)."""
    from .. import _cached_image, _default_keys
    from .._io import ReaderIO
    path = locator["image"]
    dp, dk = _default_keys.get(os.path.abspath(path), ((), ()))
    img = _cached_image(path, tuple(passwords) or dp, tuple(bitlocker_keys) or dk)
    vid = locator["volume"]
    vol = img.volume(vid, include_vss=str(vid).startswith("vss"))
    base, n = int(locator["offset"]), int(locator["length"])

    def read_at(off: int, k: int) -> bytes:
        k = max(0, min(k, n - off))
        return vol.read(base + off, k) if k else b""
    return ReaderIO(read_at, n, name=f"carved:{vid}@{base}")
