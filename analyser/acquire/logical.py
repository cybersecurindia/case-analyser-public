"""Logical acquisition of files / folders into a ZIP container with a hash manifest.

Choice of container (docs/validation/acquisition.md): AD1 is proprietary and undocumented; L01 (EnCase logical
evidence file) cannot be written by libewf (no L01 write support in any released libewf) and its file-entry
sections (ltree / ltypes) are only partly documented, so a home-grown L01 writer could not be validated against
EnCase. A ZIP (ZIP64) container is openly specified (PKWARE APPNOTE), readable by every forensic tool and by
this tool's own ingest, and - together with the manifest - preserves everything a logical image needs:

* folder structure (relative paths under the selected item's name), empty folders included;
* content (stored uncompressed by default, so each member is a byte-exact copy; deflate optional);
* timestamps: DOS time in the ZIP header plus an NTFS extra field (0x000A) with modified / accessed / created
  times at 100 ns precision, and the exact values (ns) in the manifest;
* MD5 / SHA-1 / SHA-256 per file, computed while reading, in ``_acquisition/manifest.csv`` (inside the ZIP) and
  ``<name>.zip.manifest.csv`` (next to it), plus size, attributes and any read error;
* symbolic links / junctions are recorded (target) but not followed; unreadable files are listed with the error.

Sources are opened read-only (O_RDONLY). Reading a file updates its access time on file systems that track
it - the same as any logical copy; the access times recorded in the manifest are those before the read.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import stat
import struct
import threading
import time
import zipfile
from typing import Callable

from .engine import AcquireError, Cancelled, clean_name, os_name, tool_version

READ = 1024 * 1024
MANIFEST_COLS = ["path", "type", "size", "md5", "sha1", "sha256", "modified_utc", "accessed_utc", "created_utc",
                 "mtime_ns", "atime_ns", "ctime_ns", "birthtime_ns", "mode", "attributes", "link_target", "status",
                 "error"]
EPOCH_AS_FILETIME = 116444736000000000


def _iso(ns) -> str:
    if ns is None:
        return ""
    s, frac = divmod(int(ns), 1_000_000_000)
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(s)) + f".{frac:09d}Z"


def _filetime(ns) -> int:
    return EPOCH_AS_FILETIME + int(ns) // 100 if ns is not None else 0


def _ntfs_extra(st) -> bytes:
    birth = getattr(st, "st_birthtime_ns", None)
    if birth is None and getattr(st, "st_birthtime", None):
        birth = int(st.st_birthtime * 1e9)
    if birth is None and os.name == "nt":
        birth = st.st_ctime_ns                     # on Windows st_ctime is the creation time (< 3.12)
    body = struct.pack("<IHHQQQ", 0, 1, 24, _filetime(st.st_mtime_ns), _filetime(st.st_atime_ns),
                       _filetime(birth if birth is not None else st.st_mtime_ns))
    return struct.pack("<HH", 0x000A, len(body)) + body


def _dos_time(ns) -> tuple:
    t = time.localtime(max(315532800, min(int(ns // 1_000_000_000), 4354819198)))
    return (max(1980, t.tm_year), t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec - t.tm_sec % 2)


def _walk(roots: list[str]):
    """Yield (abs_path, rel_path, kind) without following links; deterministic order."""
    for root in roots:
        root = os.path.abspath(root)
        top = os.path.basename(root.rstrip("\\/")) or root.replace(":", "").strip("\\/") or "root"
        if os.path.islink(root):
            yield root, top, "link"
            continue
        if not os.path.isdir(root):
            yield root, top, "file"
            continue
        yield root, top, "dir"
        stack = [(root, top)]
        while stack:
            d, rel = stack.pop()
            try:
                with os.scandir(d) as it:
                    ents = sorted(it, key=lambda e: e.name)
            except OSError as e:
                yield d, rel, ("error", str(e))
                continue
            subdirs = []
            for e in ents:
                r = f"{rel}/{e.name}"
                try:
                    if e.is_symlink() or (os.name == "nt" and e.is_junction()):
                        yield e.path, r, "link"
                    elif e.is_dir(follow_symlinks=False):
                        yield e.path, r, "dir"
                        subdirs.append((e.path, r))
                    else:
                        yield e.path, r, "file"
                except OSError as ex:
                    yield e.path, r, ("error", str(ex))
            stack.extend(reversed(subdirs))


def acquire_logical(paths: list[str], req: dict, *, progress: Callable[[dict], None] | None = None,
                    cancel: threading.Event | None = None, clock: Callable[[], float] = time.time) -> dict:
    cancel = cancel or threading.Event()
    if not paths:
        raise AcquireError("choose at least one file or folder")
    for p in paths:
        if not os.path.exists(p) and not os.path.islink(p):
            raise AcquireError(f"source not found: {p}")
    dest = os.path.abspath(req["dest_dir"])
    if not os.path.isdir(dest):
        raise AcquireError(f"destination folder does not exist: {dest}")
    name = clean_name(req["name"])
    zpath = os.path.join(dest, name + ".zip")
    for p in (zpath, zpath + ".txt", zpath + ".manifest.csv"):
        if os.path.exists(p):
            raise AcquireError(f"{p} already exists - an existing image is never overwritten")
    for p in paths:
        ap = os.path.abspath(p)
        if os.path.isdir(ap) and (dest + os.sep).startswith(ap.rstrip("\\/") + os.sep):
            raise AcquireError("the destination folder is inside a source folder - choose a destination outside it")
    compression = (req.get("zip_compression") or "stored").lower()
    ctype = zipfile.ZIP_DEFLATED if compression == "deflate" else zipfile.ZIP_STORED
    meta = {k: (req.get("metadata") or {}).get(k) or "" for k in
            ("case_number", "evidence_number", "examiner", "description", "notes")}
    started = clock()
    rec: dict = {"record_version": 1, "tool": "Case Analyser - Case Processor", "tool_version": tool_version(),
                 "module": "analyser.acquire 1.0 (logical)", "os": os_name(), "format": "zip",
                 "source": {"kind": "logical", "path": "; ".join(os.path.abspath(p) for p in paths),
                            "paths": [os.path.abspath(p) for p in paths],
                            "source_type": "Files and folders (logical)"},
                 "metadata": meta, "image_name": name, "dest_dir": dest,
                 "options": {"compression": "deflate" if ctype == zipfile.ZIP_DEFLATED else "stored (no compression)",
                             "verify": bool(req.get("verify", True))},
                 "started_at": started, "warnings": list(req.get("warnings") or []), "read_errors": []}
    total = 0
    for ap, _rel, kind in _walk(paths):
        if kind == "file":
            try:
                total += os.lstat(ap).st_size
            except OSError:
                pass
    rows: list[dict] = []
    counts = {"files": 0, "folders": 0, "symlinks": 0, "unreadable": 0, "bytes": 0}
    done = 0
    last = 0.0
    zf = None
    fh = None
    try:
        fh = open(zpath, "xb")
        zf = zipfile.ZipFile(fh, "w", allowZip64=True)
        for ap, rel, kind in _walk(paths):
            if cancel.is_set():
                raise Cancelled()
            row = {"path": rel, "type": kind if isinstance(kind, str) else "error", "status": "ok"}
            if isinstance(kind, tuple):
                row.update(status="error", error=kind[1])
                counts["unreadable"] += 1
                rec["read_errors"].append(f"{rel}: {kind[1]}")
                rows.append(row)
                continue
            try:
                st = os.lstat(ap)
            except OSError as e:
                row.update(status="error", error=str(e))
                counts["unreadable"] += 1
                rec["read_errors"].append(f"{rel}: {e}")
                rows.append(row)
                continue
            birth = getattr(st, "st_birthtime_ns", None)
            if birth is None and getattr(st, "st_birthtime", None):
                birth = int(st.st_birthtime * 1e9)
            row.update(mtime_ns=st.st_mtime_ns, atime_ns=st.st_atime_ns, ctime_ns=st.st_ctime_ns,
                       birthtime_ns=birth, modified_utc=_iso(st.st_mtime_ns), accessed_utc=_iso(st.st_atime_ns),
                       created_utc=_iso(birth if birth is not None else (st.st_ctime_ns if os.name == "nt" else None)),
                       mode=oct(st.st_mode), attributes=getattr(st, "st_file_attributes", "") or "")
            zi = zipfile.ZipInfo(rel + ("/" if kind == "dir" else ""), date_time=_dos_time(st.st_mtime_ns))
            zi.extra = _ntfs_extra(st)
            zi.external_attr = (st.st_mode & 0xFFFF) << 16
            if kind == "dir":
                zi.external_attr |= 0x10
                zf.writestr(zi, b"")
                counts["folders"] += 1
            elif kind == "link":
                try:
                    row["link_target"] = os.readlink(ap)
                except OSError as e:
                    row["link_target"] = f"<unreadable: {e}>"
                counts["symlinks"] += 1
            elif stat.S_ISREG(st.st_mode):
                zi.compress_type = ctype
                hs = {"md5": hashlib.md5(), "sha1": hashlib.sha1(), "sha256": hashlib.sha256()}
                n = 0
                try:
                    fd = os.open(ap, os.O_RDONLY | getattr(os, "O_BINARY", 0))
                except OSError as e:
                    row.update(status="error", error=str(e), size=st.st_size)
                    counts["unreadable"] += 1
                    rec["read_errors"].append(f"{rel}: {e}")
                    rows.append(row)
                    continue
                try:
                    with zf.open(zi, "w", force_zip64=st.st_size > 0x7FFFFFFF) as w:
                        while True:
                            if cancel.is_set():
                                raise Cancelled()
                            b = os.read(fd, READ)
                            if not b:
                                break
                            for h in hs.values():
                                h.update(b)
                            w.write(b)
                            n += len(b)
                            done += len(b)
                            now = clock()
                            if progress and now - last >= 0.5:
                                last = now
                                rate = done / max(now - started, 1e-6)
                                progress({"phase": "acquiring", "done": done, "total": max(total, done),
                                          "rate": rate, "eta": (total - done) / rate if rate and total > done
                                          else None, "current": rel})
                except OSError as e:
                    row.update(status="partial", error=f"read failed after {n} bytes: {e}")
                    counts["unreadable"] += 1
                    rec["read_errors"].append(f"{rel}: read failed after {n} bytes: {e}")
                finally:
                    os.close(fd)
                row.update({k: h.hexdigest() for k, h in hs.items()}, size=n)
                if n != st.st_size and row["status"] == "ok":
                    row["status"] = "changed"
                    row["error"] = f"size changed during acquisition ({st.st_size} -> {n} bytes)"
                    rec["warnings"].append(f"{rel}: {row['error']}")
                counts["files"] += 1
                counts["bytes"] += n
            else:
                row["type"] = "special"
                row["status"] = "skipped"
                row["error"] = "not a regular file (device, socket or pipe) - not copied"
            rows.append(row)
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=MANIFEST_COLS, extrasaction="ignore", lineterminator="\r\n")
        w.writeheader()
        for r in rows:
            w.writerow(r)
        man = buf.getvalue().encode("utf-8")
        info = json.dumps({"tool": rec["tool"], "tool_version": rec["tool_version"], "metadata": meta,
                           "sources": rec["source"]["paths"], "started_at_utc": _iso(int(started * 1e9)),
                           "counts": counts, "manifest_sha256": hashlib.sha256(man).hexdigest()},
                          indent=1, sort_keys=True).encode("utf-8")
        zf.writestr(zipfile.ZipInfo("_acquisition/manifest.csv", date_time=_dos_time(started * 1e9)), man)
        zf.writestr(zipfile.ZipInfo("_acquisition/acquisition.json", date_time=_dos_time(started * 1e9)), info)
        zf.close()
        fh.close()
        with open(zpath + ".manifest.csv", "xb") as f:
            f.write(man)
        counts["manifest_sha256"] = hashlib.sha256(man).hexdigest()
        rec["logical"] = counts
        rec["image_path"] = zpath
        rec["segments"] = [{"path": zpath, "size": os.path.getsize(zpath)},
                           {"path": zpath + ".manifest.csv", "size": len(man)}]
        hs = {"md5": hashlib.md5(), "sha1": hashlib.sha1(), "sha256": hashlib.sha256()}
        with open(zpath, "rb") as f:
            for b in iter(lambda: f.read(READ), b""):
                for h in hs.values():
                    h.update(b)
        rec["acquisition_hashes"] = {k: h.hexdigest() for k, h in hs.items()}
        rec["finished_at"] = clock()
        rec["status"] = "acquired"
    except Cancelled:
        rec.update(status="cancelled", finished_at=clock())
        _drop(fh, zpath, rec, req)
        return rec
    except Exception as e:  # noqa: BLE001
        rec.update(status="failed", error=f"{type(e).__name__}: {e}", finished_at=clock())
        _drop(fh, zpath, rec, req)
        return rec
    if rec["options"]["verify"]:
        rec["verification"] = verify_zip(zpath, rows, rec["acquisition_hashes"], clock=clock, cancel=cancel)
        r = rec["verification"].get("result")
        rec["status"] = "verified" if r == "match" else ("cancelled" if r == "cancelled" else "verification_failed")
    return rec


def _drop(fh, zpath, rec, req):
    try:
        if fh is not None:
            fh.close()
    except Exception:  # noqa: BLE001
        pass
    rec["partial_files"] = []
    if os.path.exists(zpath):
        if req.get("keep_partial"):
            rec["partial_files"].append(zpath)
        else:
            try:
                os.remove(zpath)
            except OSError:
                rec["partial_files"].append(zpath)


def verify_zip(zpath: str, rows: list[dict], expected: dict, *, clock=time.time, cancel=None) -> dict:
    """Re-read the ZIP: re-hash every member and compare with the manifest; re-hash the ZIP file itself."""
    v: dict = {"started_at": clock(), "reader": "Python zipfile (ZIP64)"}
    want = {r["path"]: r for r in rows if r.get("type") == "file" and r.get("sha256")}
    bad = []
    checked = 0
    try:
        with zipfile.ZipFile(zpath) as z:
            names = set(z.namelist())
            for path, r in want.items():
                if cancel is not None and cancel.is_set():
                    v.update(result="cancelled", finished_at=clock())
                    return v
                if path not in names:
                    bad.append({"path": path, "problem": "missing from the container"})
                    continue
                h = hashlib.sha256()
                m = hashlib.md5()
                with z.open(path) as f:
                    for b in iter(lambda: f.read(READ), b""):
                        h.update(b)
                        m.update(b)
                checked += 1
                if h.hexdigest() != r["sha256"] or m.hexdigest() != r["md5"]:
                    bad.append({"path": path, "problem": "content hash differs from the manifest"})
    except (zipfile.BadZipFile, OSError) as e:
        v.update(result="error", error=f"the container could not be re-opened: {e}", finished_at=clock())
        return v
    hs = {"md5": hashlib.md5(), "sha1": hashlib.sha1(), "sha256": hashlib.sha256()}
    with open(zpath, "rb") as f:
        for b in iter(lambda: f.read(READ), b""):
            for x in hs.values():
                x.update(b)
    got = {k: x.hexdigest() for k, x in hs.items()}
    v["hashes"] = got
    v["compare"] = {k: {"acquired": expected.get(k), "verified": got[k], "match": expected.get(k) == got[k]}
                    for k in got}
    v["files_checked"] = checked
    v["file_mismatches"] = bad
    v["result"] = "match" if not bad and all(c["match"] for c in v["compare"].values()) else "mismatch"
    v["finished_at"] = clock()
    return v
