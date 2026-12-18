"""Physical / volume / file / image acquisition to E01 or raw (dd) - docs/validation/acquisition.md.

Pipeline: a reader thread reads the source (read-only) in sector-aligned blocks; on a read error the block is
retried N times, then read sector by sector (each sector retried N times); sectors that still fail are replaced
by zeros and recorded (first sector + count), exactly like FTK Imager / ewfacquire. The main thread hashes every
block with MD5, SHA-1 and SHA-256 (the "acquisition hashes", over the data as written, zero-filled sectors
included) and hands it to the writer (E01: own EWF writer with zlib compression in a small thread pool; raw:
split .001/.002 ...). After writing, the image is re-opened with the image engine (libewf / raw reader), every
byte is re-read and re-hashed ("verification hashes") and compared. The acquisition log (TXT + PDF) and a JSON
record are written next to the image.

The source is never written: devices are opened with O_RDONLY / GENERIC_READ only, files with O_RDONLY.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import queue
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from .ewf_writer import DEFAULT_SEGMENT, EwfWriter, segment_extension
from .sources import Source

BLOCK = 1024 * 1024
MODULE_VERSION = "1.0"
FORMATS = ("e01", "raw")


class AcquireError(Exception):
    pass


class Cancelled(Exception):
    pass


def tool_version() -> str:
    try:
        from analyser.core.version import TOOL_VERSION
        return TOOL_VERSION
    except Exception:  # noqa: BLE001
        return "unknown"


def os_name() -> str:
    return f"{platform.system()} {platform.release()}".strip()


_BAD_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def clean_name(name: str) -> str:
    n = _BAD_NAME.sub("_", (name or "").strip()).strip(". ")
    if not n:
        raise AcquireError("give the image a file name")
    return n[:120]


def output_files(fmt: str, base: str) -> list[str]:
    """Files whose existence blocks the acquisition (never overwrite)."""
    if fmt == "e01":
        return [f"{base}.E01", f"{base}.E01.txt"]
    if fmt == "raw":
        return [f"{base}.001", f"{base}.001.txt"]
    return [base]


# ------------------------------------------------------------------------------------------ raw writer
class RawSplitWriter:
    """Raw (dd) image split in segments ``name.001``, ``.002`` ... (``segment_size`` 0 = one file ``name.001``)."""

    def __init__(self, base: str, segment_size: int = 0):
        self.base = base
        self.segment_size = int(segment_size or 0)
        if self.segment_size and self.segment_size < 512:
            raise AcquireError("segment size too small")
        self.paths: list[str] = []
        self._f = None
        self._in_seg = 0
        self._open_next()

    def _open_next(self):
        if self._f:
            self._f.close()
        n = len(self.paths) + 1
        if n > 999:
            raise AcquireError("more than 999 raw segments - choose a larger segment size")
        p = f"{self.base}.{n:03d}"
        self._f = open(p, "xb")           # never overwrites
        self.paths.append(p)
        self._in_seg = 0

    def write(self, data: bytes):
        mv = memoryview(data)
        while len(mv):
            if self.segment_size and self._in_seg >= self.segment_size:
                self._open_next()
            n = len(mv) if not self.segment_size else min(len(mv), self.segment_size - self._in_seg)
            self._f.write(mv[:n])
            self._in_seg += n
            mv = mv[n:]

    def close(self, *_a, **_k) -> list[str]:
        if self._f and not self._f.closed:
            self._f.flush()
            os.fsync(self._f.fileno())
            self._f.close()
        return self.paths

    def abort(self) -> list[str]:
        if self._f and not self._f.closed:
            self._f.close()
        return self.paths


# ------------------------------------------------------------------------------------------ reading
class _Reader:
    """Reads blocks with retry / sector fallback / zero-fill; records bad sector ranges."""

    def __init__(self, src: Source, sector_size: int, retries: int, log: list):
        self.src = src
        self.ss = sector_size
        self.retries = max(0, int(retries))
        self.bad: list[list[int]] = []      # [first_sector, count]
        self.log = log
        self.error_count = 0

    def _try(self, off: int, n: int):
        last = None
        for _ in range(self.retries + 1):
            try:
                return self.src.read(off, n), None
            except OSError as e:
                last = e
        return None, last

    def _bad(self, sector: int, err):
        self.error_count += 1
        if self.bad and self.bad[-1][0] + self.bad[-1][1] == sector:
            self.bad[-1][1] += 1
        else:
            self.bad.append([sector, 1])
            if len(self.log) < 500:
                self.log.append(f"read error at sector {sector} (offset {sector * self.ss}): {err}")

    def block(self, off: int, n: int) -> bytes:
        data, err = self._try(off, n)
        if data is not None:
            return data
        buf = bytearray(n)
        for s in range(off, off + n, self.ss):
            k = min(self.ss, off + n - s)
            d, e = self._try(s, k)
            if d is None:
                self._bad(s // self.ss, e)
            else:
                buf[s - off:s - off + k] = d
        return bytes(buf)


# ------------------------------------------------------------------------------------------ acquisition
def acquire(src: Source, req: dict, *, progress: Callable[[dict], None] | None = None,
            cancel: threading.Event | None = None, clock: Callable[[], float] = time.time) -> dict:
    """Image ``src`` per ``req`` (see analyser/features/acquire.py ``normalise``). Returns the record dict."""
    cancel = cancel or threading.Event()
    fmt = req["format"]
    if fmt not in FORMATS:
        raise AcquireError(f"output format must be one of {FORMATS}")
    dest = os.path.abspath(req["dest_dir"])
    if not os.path.isdir(dest):
        raise AcquireError(f"destination folder does not exist: {dest}")
    name = clean_name(req["name"])
    base = os.path.join(dest, name)
    for p in output_files(fmt, base):
        if os.path.exists(p):
            raise AcquireError(f"{p} already exists - an existing image or log is never overwritten; choose "
                               "another name or folder")
    ss = int(req.get("sector_size") or src.sector_size or 512)
    if ss <= 0 or ss % 512:
        raise AcquireError("sector size must be a multiple of 512")
    size = int(src.size)
    if size <= 0:
        raise AcquireError("the source is empty (0 bytes) - nothing to image")
    pad = (-size) % ss if fmt == "e01" else 0
    media_size = size + pad
    meta = {k: (req.get("metadata") or {}).get(k) or "" for k in
            ("case_number", "evidence_number", "examiner", "description", "notes")}
    sdesc = src.describe()
    meta["model"] = sdesc.get("model") or ""
    meta["serial"] = sdesc.get("serial") or ""
    errors_log: list[str] = []
    started = clock()
    rec: dict = {
        "record_version": 1, "tool": "Case Analyser - Case Processor", "tool_version": tool_version(),
        "module": f"analyser.acquire {MODULE_VERSION}", "os": os_name(), "format": fmt,
        "source": sdesc, "metadata": meta, "image_name": name, "dest_dir": dest,
        "options": {"compression_level": int(req.get("compression_level", 6)) if fmt == "e01" else None,
                    "segment_size": int(req.get("segment_size") or 0), "sector_size": ss,
                    "sectors_per_chunk": int(req.get("sectors_per_chunk") or 64) if fmt == "e01" else None,
                    "read_retries": int(req.get("retries", 2)), "verify": bool(req.get("verify", True)),
                    "block_size": BLOCK},
        "source_size": size, "media_size": media_size, "padding_bytes": pad,
        "started_at": started, "warnings": list(req.get("warnings") or []),
    }
    if pad:
        rec["warnings"].append(f"the source size ({size} bytes) is not a whole number of {ss}-byte sectors; "
                               f"E01 stores whole sectors, so {pad} zero bytes were appended to the last sector. "
                               "The acquisition hashes cover the padded media; the hash of the source bytes alone "
                               "is recorded as source_hashes.")
    pool = ThreadPoolExecutor(max_workers=max(1, min(3, (os.cpu_count() or 2) - 1))) if fmt == "e01" else None
    if fmt == "e01":
        writer = EwfWriter(base, media_size=media_size, bytes_per_sector=ss,
                           sectors_per_chunk=rec["options"]["sectors_per_chunk"],
                           compression_level=rec["options"]["compression_level"],
                           segment_size=rec["options"]["segment_size"] or DEFAULT_SEGMENT, metadata=meta,
                           media_type="removable" if sdesc.get("removable") else "fixed",
                           physical=src.kind == "device", acquired_at=started, system_at=started,
                           software_version=tool_version(), os_name=os_name(), compress_pool=pool)
    else:
        writer = RawSplitWriter(base, rec["options"]["segment_size"])
    reader = _Reader(src, ss, rec["options"]["read_retries"], errors_log)
    hashers = {"md5": hashlib.md5(), "sha1": hashlib.sha1(), "sha256": hashlib.sha256()}
    q: queue.Queue = queue.Queue(maxsize=4)
    stop = threading.Event()

    def produce():
        try:
            off = 0
            while off < size and not stop.is_set():
                n = min(BLOCK, size - off)
                q.put((off, reader.block(off, n)))
                off += n
            q.put(None)
        except BaseException as e:  # noqa: BLE001
            q.put(e)

    hpool = ThreadPoolExecutor(max_workers=3)
    t = threading.Thread(target=produce, name="acquire-read", daemon=True)
    done = 0
    last_tick = 0.0
    ok = False
    try:
        t.start()
        while True:
            if cancel.is_set():
                raise Cancelled()
            item = q.get()
            if item is None:
                break
            if isinstance(item, BaseException):
                raise AcquireError(f"reading the source failed: {item}") from item
            _off, data = item
            futs = [hpool.submit(h.update, data) for h in hashers.values()]   # hashlib releases the GIL
            writer.write(data)
            for f in futs:
                f.result()
            done += len(data)
            now = clock()
            if progress and (now - last_tick >= 0.5 or done == size):
                last_tick = now
                el = max(now - started, 1e-6)
                rate = done / el
                progress({"phase": "acquiring", "done": done, "total": size, "rate": rate,
                          "eta": (size - done) / rate if rate else None, "bad_sectors": reader.error_count})
        if pad:
            src_h = {k: h.copy().hexdigest() for k, h in hashers.items()}
            rec["source_hashes"] = src_h
            for h in hashers.values():
                h.update(b"\0" * pad)
            writer.write(b"\0" * pad)
        acq = {k: h.hexdigest() for k, h in hashers.items()}
        rec["acquisition_hashes"] = acq
        rec["bad_sector_ranges"] = [{"first_sector": a, "count": c} for a, c in reader.bad]
        rec["bad_sector_count"] = reader.error_count
        rec["read_errors"] = errors_log
        paths = writer.close(acq["md5"], acq["sha1"], [(a, c) for a, c in reader.bad])
        rec["segments"] = [{"path": p, "size": os.path.getsize(p)} for p in paths]
        rec["image_path"] = paths[0]
        rec["finished_at"] = clock()
        ok = True
    except Cancelled:
        stop.set()
        rec["status"] = "cancelled"
        rec["finished_at"] = clock()
        _cleanup(writer, rec, req)
        return rec
    except Exception as e:  # noqa: BLE001
        stop.set()
        rec["status"] = "failed"
        rec["error"] = f"{type(e).__name__}: {e}"
        rec["finished_at"] = clock()
        _cleanup(writer, rec, req)
        return rec
    finally:
        stop.set()
        try:                                  # unblock the reader thread
            while True:
                q.get_nowait()
        except queue.Empty:
            pass
        hpool.shutdown(wait=True)
        if pool:
            pool.shutdown(wait=True)
        if not ok and t.is_alive():
            t.join(timeout=5)
    rec["status"] = "acquired"
    if rec["options"]["verify"]:
        rec["verification"] = verify_image(rec["image_path"], acq, progress=progress, cancel=cancel, clock=clock,
                                           expect_size=media_size)
        v = rec["verification"]
        rec["status"] = "verified" if v.get("result") == "match" else (
            "cancelled" if v.get("result") == "cancelled" else "verification_failed")
    return rec


def _cleanup(writer, rec: dict, req: dict):
    paths = writer.abort()
    rec["partial_files"] = []
    for p in paths:
        if req.get("keep_partial"):
            rec["partial_files"].append(p)
            continue
        try:
            os.remove(p)                       # only files this run created (opened with mode 'x')
        except OSError:
            rec["partial_files"].append(p)


def verify_image(image_path: str, expected: dict, *, progress=None, cancel=None, clock=time.time,
                 expect_size: int | None = None) -> dict:
    """Re-open the written image with the image engine (libewf for E01) and re-hash every byte."""
    from analyser.image import open_image
    v: dict = {"started_at": clock(), "reader": None}
    try:
        img = open_image(image_path)
    except Exception as e:  # noqa: BLE001
        v.update(result="error", error=f"the image could not be re-opened: {type(e).__name__}: {e}",
                 finished_at=clock())
        return v
    try:
        v["reader"] = "libewf (pyewf)" if img.format == "ewf" else f"image engine ({img.format})"
        v["media_size"] = img.size
        hs = {"md5": hashlib.md5(), "sha1": hashlib.sha1(), "sha256": hashlib.sha256()}
        off = 0
        last = 0.0
        t0 = clock()
        while off < img.size:
            if cancel is not None and cancel.is_set():
                v.update(result="cancelled", finished_at=clock())
                return v
            try:
                d = img.read(off, min(BLOCK * 4, img.size - off))
            except Exception as e:  # noqa: BLE001 - e.g. a chunk checksum error in a damaged image
                v.update(result="mismatch", error=f"the image could not be read back at offset {off}: "
                                                  f"{type(e).__name__}: {e}", finished_at=clock())
                return v
            if not d:
                break
            for h in hs.values():
                h.update(d)
            off += len(d)
            now = clock()
            if progress and (now - last >= 0.5 or off >= img.size):
                last = now
                rate = off / max(now - t0, 1e-6)
                progress({"phase": "verifying", "done": off, "total": img.size, "rate": rate,
                          "eta": (img.size - off) / rate if rate else None})
        got = {k: h.hexdigest() for k, h in hs.items()}
        v["hashes"] = got
        v["compare"] = {k: {"acquired": expected.get(k), "verified": got[k],
                            "match": expected.get(k) == got[k]} for k in got}
        stored = {}
        try:
            acq = img.acquisition() or {}
            stored = {k: acq.get(k) for k in ("md5", "sha1") if acq.get(k)}
        except Exception:  # noqa: BLE001
            pass
        if stored:
            v["stored_in_image"] = stored
            v["stored_match"] = all(stored[k] == expected.get(k) for k in stored)
        size_ok = expect_size is None or img.size == expect_size
        v["size_match"] = size_ok
        v["result"] = "match" if size_ok and all(c["match"] for c in v["compare"].values()) and \
            v.get("stored_match", True) else "mismatch"
    finally:
        img.close()
    v["finished_at"] = clock()
    return v


def write_record(rec: dict, *, pdf: bool = True) -> dict:
    """Acquisition log (TXT, PDF) + JSON record next to the image. Returns {path: sha256}."""
    from .log import render_pdf, render_text
    first = rec.get("image_path") or os.path.join(rec["dest_dir"], rec["image_name"] + (
        ".E01" if rec["format"] == "e01" else ".001" if rec["format"] == "raw" else ".zip"))
    if rec.get("status") in ("cancelled", "failed"):
        first = os.path.join(rec["dest_dir"], rec["image_name"] + ".acquisition-" + rec["status"])
    txt_path = first + ".txt"
    n = 1
    while os.path.exists(txt_path):
        n += 1
        txt_path = f"{first}.{n}.txt"
    text = render_text(rec)
    with open(txt_path, "x", encoding="utf-8", newline="\r\n") as f:
        f.write(text)
    out = {txt_path: _sha256(txt_path)}
    rec["log_txt"] = txt_path
    if pdf:
        pdf_path = txt_path[:-4] + ".pdf"
        try:
            render_pdf(text, pdf_path, title=f"Acquisition log - {rec['image_name']}")
            out[pdf_path] = _sha256(pdf_path)
            rec["log_pdf"] = pdf_path
        except Exception as e:  # noqa: BLE001 - the TXT log is authoritative; PDF is a convenience copy
            rec.setdefault("warnings", []).append(f"PDF log not written: {type(e).__name__}: {e}")
    json_path = txt_path[:-4] + ".json"
    with open(json_path, "x", encoding="utf-8") as f:
        json.dump(rec, f, indent=1, sort_keys=True, default=str)
    out[json_path] = _sha256(json_path)
    rec["log_json"] = json_path
    rec["log_sha256"] = out
    return out


def _sha256(p: str) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


__all__ = ["acquire", "verify_image", "write_record", "AcquireError", "RawSplitWriter", "segment_extension"]
