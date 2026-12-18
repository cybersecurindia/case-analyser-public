"""File carving from unallocated space (read-only) + SQLite deleted-record recovery.

    from analyser.image import open_image
    from analyser.image.carve import carve_volume
    vol = open_image("disk.E01").volumes()[0]
    rep = carve_volume(vol, options={"types": ["jpeg", "pdf"]}, workers=4, progress=cb, cancel=is_cancelled)
    for f in rep["files"]: f["offset"], f["length"], f["type"], f["validation"], f["sha256"]

Ranges come from ``FileSystem.unallocated_ranges()`` (volume-relative, decrypted content for BitLocker/LUKS), or
the whole volume when it has no readable file system (or when ``scope='volume'``: then headers inside allocated
files are skipped unless ``skip_allocated=False``). File slack (``FileSystem.slack_ranges()``) is scanned separately
(:func:`carve_slack`). Carved data is contiguous from the header, except JPEGs reassembled by bifragment gap
carving (fragments.py), whose result lists its media ``runs``. Carved files never get an original name or path. Nothing is ever written to the image (all access goes through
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
from .scanner import SkipIndex, make_pieces, merge_results, normalise, scan_piece, scan_slack

__all__ = ["carve_volume", "carve_ranges", "carve_slack", "carved_locator", "open_carved", "normalise", "carvers",
           "recover_sqlite_records", "volume_geometry", "type_catalogue"]


def recover_sqlite_records(data: bytes, **kw) -> dict:
    from .sqlite_recover import recover_records
    return recover_records(data, **kw)


def volume_geometry(volume) -> dict:
    """Cluster grid of the volume's file system ({cluster_size, cluster_base}) for fragment recovery, or {}."""
    try:
        fs = volume.open_fs()
    except Exception:  # noqa: BLE001
        return {}
    if fs is None:
        return {}
    cs = getattr(fs, "cluster_size", None) or getattr(fs, "block_size", None)
    if not cs:
        return {}
    base = getattr(fs, "heap_offset", 0) or 0
    return {"cluster_size": int(cs), "cluster_base": int(base) % int(cs)}


def _fs(volume):
    try:
        return volume.open_fs()
    except Exception:  # noqa: BLE001
        return None


def slack_ranges(volume, cancel=None) -> list[tuple[int, int, str]]:
    fs = _fs(volume)
    if fs is None:
        return []
    return list(fs.slack_ranges(cancel=cancel))


def allocated_runs(volume, cancel=None) -> list[tuple[int, int]]:
    fs = _fs(volume)
    if fs is None:
        return []
    return list(fs.file_data_runs(cancel=cancel))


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
    skip = SkipIndex(spec["skip"]) if spec.get("skip") else None
    out = []
    for start, hit_end, range_end in spec["pieces"]:
        out += scan_piece(r, start, hit_end, range_end, o, skip=skip)
    return {"results": out, "bytes": sum(h - s for s, h, _ in spec["pieces"]), "read": r.bytes_read}


# --------------------------------------------------------------------------- parent side
def carve_ranges(read_fn: Callable[[int, int], bytes], size: int, ranges: Iterable[tuple[int, int]],
                 options: dict | None = None, *, progress: Callable | None = None,
                 cancel: Callable[[], bool] | None = None, worker_spec: dict | None = None,
                 workers: int = 0, skip_runs: list | None = None) -> dict:
    """Carve the given (offset, length) ranges of a byte source. ``worker_spec`` = {"image", "volume",
    "passwords", "bitlocker_keys"} enables ``workers`` processes (each reopens the image read-only).
    ``skip_runs``: (offset, length) runs of allocated file data - headers inside them are ignored."""
    o = normalise(options)
    ranges = sorted((int(a), int(b)) for a, b in ranges if b > 0)
    if o["fragments"] and "_unalloc" not in o and o["scope"] == "unallocated":
        o["_unalloc"] = ranges                     # bifragment continuations must lie in carved space
    skip = SkipIndex(skip_runs) if skip_runs else None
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
            futs = {ex.submit(_run_task, {**worker_spec, "opts": o, "pieces": t, "skip": skip_runs}): t
                    for t in tasks}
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
                results += scan_piece(reader, start, hit_end, range_end, o, cancel=cancel, skip=skip)
                done += hit_end - start
                tick()
    dropped = [r for r in results if r.get("dropped")]
    files = merge_results(results)
    for f in files:
        f.setdefault("source", "unallocated" if o["scope"] == "unallocated" else "volume")
    return {"files": files, "stats": {"ranges": len(ranges), "bytes_scanned": total, "tasks": len(tasks),
                                      "found": len(files), "by_type": type_stats(files),
                                      "invalid_dropped": sum(1 for r in dropped if r.get("drop_reason") != "below minimum size"),
                                      "too_small_dropped": sum(1 for r in dropped
                                                               if r.get("drop_reason") == "below minimum size"),
                                      "fragmented": sum(1 for f in files if f.get("runs")),
                                      "load_errors": dict(getattr(carvers, "LOAD_ERRORS", {}) or {}),
                                      "seconds": round(time.monotonic() - t0, 2),
                                      "options": {k: o[k] for k in ("types", "alignment", "keep_invalid", "scope",
                                                                    "skip_allocated", "fragments")}}}


def type_stats(files: list[dict]) -> dict:
    by_type: dict = {}
    for f in files:
        d = by_type.setdefault(f["type"], {"valid": 0, "partial": 0, "invalid": 0})
        d[f["validation"]] = d.get(f["validation"], 0) + 1
    return by_type


def carve_slack(volume, options: dict | None = None, *, slack: list | None = None,
                progress: Callable | None = None, cancel: Callable[[], bool] | None = None) -> dict:
    """Carve objects + readable text fragments from the file slack of every allocated file of the volume."""
    o = normalise(options)
    t0 = time.monotonic()
    if slack is None:
        slack = slack_ranges(volume, cancel=cancel)
    res, st = scan_slack(volume.read, slack, o, cancel=cancel, progress=progress)
    if cancel and cancel():
        raise OperationCancelled("carving cancelled")
    st["seconds"] = round(time.monotonic() - t0, 2)
    st["by_type"] = type_stats(res)
    return {"files": res, "stats": st}


def carve_volume(volume, ranges: Iterable[tuple[int, int]] | None = None, options: dict | None = None, *,
                 workers: int = 0, passwords: Iterable[str] = (), bitlocker_keys: Iterable[str] = (),
                 progress: Callable | None = None, cancel: Callable[[], bool] | None = None) -> dict:
    src = "given ranges"
    o = dict(options or {})
    skip_runs = None
    if ranges is None:
        if o.get("scope") == "volume":
            ranges, src = [(0, int(volume.size))], "whole volume"
            if o.get("skip_allocated", True):
                skip_runs = allocated_runs(volume, cancel=cancel)
                src += " (signatures inside allocated files skipped)"
        else:
            ranges, src = volume_ranges(volume)
    for k, v in volume_geometry(volume).items():
        o.setdefault(k, v)
    options = o
    spec = None
    img = getattr(volume, "image", None)
    if workers > 0 and img is not None and getattr(img, "path", None):
        spec = {"image": img.path, "volume": volume.id, "passwords": list(passwords),
                "bitlocker_keys": list(bitlocker_keys)}
    rep = carve_ranges(volume.read, volume.size, ranges, options, progress=progress, cancel=cancel,
                       worker_spec=spec, workers=workers, skip_runs=skip_runs)
    rep["stats"]["source"] = src
    return rep


# --------------------------------------------------------------------------- carved locators
def carved_locator(image_path: str, volume_id: str, res: dict) -> dict:
    """JSON-able locator of a carved file (no secrets)."""
    loc = {"v": 1, "kind": "carved", "image": image_path, "volume": volume_id, "offset": int(res["offset"]),
           "length": int(res["length"]),
           "carve": {k: res.get(k) for k in ("type", "ext", "mime", "validation", "method", "detail", "sha256",
                                             "source", "slack_of")}}
    if res.get("runs"):
        loc["runs"] = [[int(a), int(b)] for a, b in res["runs"]]
    return loc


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
    runs = [(int(a), int(b)) for a, b in (locator.get("runs") or [])]
    if runs:
        return ReaderIO(runs_reader(vol.read, runs), sum(b for _, b in runs), name=f"carved:{vid}@{base}+runs")

    def read_at(off: int, k: int) -> bytes:
        k = max(0, min(k, n - off))
        return vol.read(base + off, k) if k else b""
    return ReaderIO(read_at, n, name=f"carved:{vid}@{base}")


def runs_reader(read_fn: Callable[[int, int], bytes], runs: list[tuple[int, int]]):
    """read_at(off, n) over the logical concatenation of (offset, length) runs."""
    starts, acc = [], 0
    for _a, b in runs:
        starts.append(acc)
        acc += b
    total = acc

    def read_at(off: int, k: int) -> bytes:
        out = []
        end = min(total, off + k)
        i = 0
        while off < end and i < len(runs):
            a, b = runs[i]
            s = starts[i]
            if off >= s + b:
                i += 1
                continue
            m = min(end, s + b) - off
            out.append(read_fn(a + (off - s), m))
            off += m
            i += 1
        return b"".join(out)
    return read_at


# --------------------------------------------------------------------------- type catalogue (UI / API)
GROUP_OF = {
    "jpeg": "Pictures", "png": "Pictures", "gif": "Pictures", "pdf": "Documents", "zip": "Archives",
    "ole": "Documents", "sqlite": "System", "eml": "Mail", "mbox": "Mail", "text": "Documents",
}
_GROUP_ORDER = ("Documents", "Mail", "Pictures", "Video", "Audio", "Archives", "System", "Financial", "Other")


def type_catalogue() -> dict:
    """Every carvable type with label / group / default flag (extension modules may export TYPE_INFO
    {type: {"label", "group"}}); groups in display order."""
    info: dict = {}
    for mod in ("carvers", "carvers_docs", "carvers_media", "carvers_misc"):
        try:
            m = __import__(f"{__name__}.{mod}", fromlist=["x"])
        except Exception:  # noqa: BLE001
            continue
        for k, v in (getattr(m, "TYPE_INFO", None) or {}).items():
            info.setdefault(k, dict(v))
    out = []
    for t in carvers.ALL_TYPES:
        i = info.get(t, {})
        out.append({"type": t, "label": i.get("label") or t.upper(), "group": i.get("group") or GROUP_OF.get(t)
                    or "Other", "default": t in carvers.DEFAULT_TYPES,
                    "max_size": carvers.MAX_SIZE.get(t)})
    groups = [g for g in _GROUP_ORDER if any(x["group"] == g for x in out)]
    groups += sorted({x["group"] for x in out} - set(groups))
    return {"types": out, "groups": groups, "load_errors": dict(getattr(carvers, "LOAD_ERRORS", {}) or {})}
