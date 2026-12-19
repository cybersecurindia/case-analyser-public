"""Container expansion (runs inside worker processes).

Every expander receives a source (path or bytes) and a ChildSink. The sink
enforces the guards (max_members, max_expand_bytes budget, max_ratio per
member), keeps children inline up to INLINE_MAX bytes and spills bigger ones
to temp files under <case>/tmp/. Expanders never raise for damaged input in a
way that loses already-found children: the worker catches the exception and
marks the container 'corrupt' while keeping the children collected so far.
"""
from __future__ import annotations

import bz2
import email
import email.header
import email.policy
import email.utils
import gzip
import io
import lzma
import os
import re
import shutil
import struct
import tarfile
import tempfile
import time
import zipfile
from email.parser import BytesHeaderParser
from typing import BinaryIO, Callable

from . import archivetools
from .options import (DOC_CONTAINER_KINDS, INLINE_MAX, INLINE_TOTAL_MAX, MIN_RATIO_ALLOWANCE,
                      clean_member_path, safe_name)

READ_CHUNK = 1024 * 1024

# --- media-artifacts --- thumbnail caches, browser-cache entries, Motion Photos: their derived objects (thumbnails,
# cached bodies, embedded videos) are children of a document-like container (is_container only when children exist).
MEDIA_KINDS = {"media_thumbcache", "media_thumbsdb", "media_motion_photo", "web_cache_entry", "web_cache_safari"}
DOC_CONTAINER_KINDS.update(MEDIA_KINDS)
# --- end media-artifacts ---


class LimitReached(Exception):
    """Raised to abort the whole container (members or budget exhausted)."""


class ChildBuffer:
    """Accumulates one member's bytes with limits; spills to a temp file when large."""

    def __init__(self, sink: "ChildSink", allowance: int):
        self.sink = sink
        self.allowance = allowance
        self.size = 0
        self.buf = io.BytesIO()
        self.tmp_path: str | None = None
        self.fh: BinaryIO | None = None
        self.exceeded = False
        self.budget_limited = allowance >= sink.budget

    def write(self, b) -> int:
        n = len(b)
        if self.exceeded:
            self.size += n
            return n
        if self.size + n > self.allowance:
            self.exceeded = True
            self._discard()
            self.size += n
            return n
        self.size += n
        self.sink.budget -= n
        if self.fh is not None:
            self.fh.write(b)
        else:
            self.buf.write(b)
            if self.size > INLINE_MAX or self.sink.inline_bytes + self.size > INLINE_TOTAL_MAX:
                self._spill()
        return n

    def _spill(self):
        fd, self.tmp_path = tempfile.mkstemp(prefix="m-", suffix=".bin", dir=self.sink.tmp_dir)
        self.fh = os.fdopen(fd, "wb")
        self.fh.write(self.buf.getvalue())
        self.buf = io.BytesIO()

    def _discard(self):
        if not getattr(self, "_refunded", False):
            self.sink.budget += self.size  # give back what this member consumed
            self._refunded = True
        self.buf = io.BytesIO()
        if self.fh is not None:
            self.fh.close()
            self.fh = None
        if self.tmp_path:
            try:
                os.remove(self.tmp_path)
            except OSError:
                pass
            self.tmp_path = None

    def close(self):
        if self.fh is not None:
            self.fh.close()
            self.fh = None

    def abandon(self):
        self.close()
        self._discard()


class ChildSink:
    def __init__(self, tmp_dir: str, opts: dict, budget: int, src_size: int):
        self.tmp_dir = tmp_dir
        self.opts = opts
        self.budget = budget          # remaining bytes for max_expand_bytes of the top-level file
        self.src_size = src_size      # compressed size of the container (for whole-archive ratio)
        self.children: list[dict] = []
        self.inline_bytes = 0
        self.expanded = 0
        self.status: str | None = None
        self.detail: str | None = None
        self.max_members = opts["max_members"]
        self.max_ratio = opts["max_ratio"]
        self.ratio_min = opts.get("ratio_min_bytes", MIN_RATIO_ALLOWANCE)
        self.passwords: list[str] = list(opts.get("passwords") or [])
        self.item_meta: dict = {}      # merged into the container item's meta (e.g. rar_volume_of)
        self.artifacts: list[dict] = []  # container-level artifacts (mobile device.info; analyser/ingest/logical)
        self.use_tools = bool(opts.get("use_external_tools", True))

    # ------------------------------------------------------------- guards
    def set_status(self, status: str, detail: str):
        # 'limit' and 'encrypted' are more informative than 'corrupt' only if nothing worse yet
        if self.status is None:
            self.status, self.detail = status, detail

    def check_room(self) -> bool:
        if len(self.children) >= self.max_members:
            self.set_status("limit", f"max_members ({self.max_members}) reached; remaining members skipped")
            raise LimitReached()
        if self.budget <= 0:
            self.set_status("limit", "max_expand_bytes reached; remaining members skipped")
            raise LimitReached()
        return True

    def allowance(self, comp_size: int | None) -> int:
        a = self.budget
        if comp_size is not None and self.max_ratio > 0:
            a = min(a, max(int(self.max_ratio * max(comp_size, 1)), self.ratio_min))
        return max(a, 0)

    # ------------------------------------------------------------ adding
    def add_placeholder(self, member: str, status: str, detail: str, size: int | None = None,
                        mtime: float | None = None, name: str | None = None):
        self.check_room()
        member = clean_member_path(member) or "unnamed"
        self.children.append({"member": member, "name": name or member.rsplit("/", 1)[-1], "mtime": mtime,
                              "size": size, "data": None, "tmp": None, "status": status, "detail": detail})

    def new_buffer(self, comp_size: int | None = None) -> ChildBuffer:
        self.check_room()
        return ChildBuffer(self, self.allowance(comp_size))

    def commit_buffer(self, cb: ChildBuffer, member: str, mtime: float | None = None,
                      name: str | None = None, comp_size: int | None = None, declared: int | None = None):
        cb.close()
        member = clean_member_path(member) or "unnamed"
        name = name or member.rsplit("/", 1)[-1]
        if cb.exceeded:
            if cb.budget_limited:
                self.set_status("limit", "max_expand_bytes reached")
                detail = f"max_expand_bytes reached while expanding member ({cb.size} bytes read)"
            else:
                detail = (f"expansion ratio exceeds {self.max_ratio:g}:1 "
                          f"(compressed {comp_size} bytes, expands to >{cb.allowance} bytes)")
            self.children.append({"member": member, "name": name, "mtime": mtime, "size": declared or cb.size,
                                  "data": None, "tmp": None, "status": "limit", "detail": detail})
            return
        self.expanded += cb.size
        if cb.tmp_path:
            ch = {"data": None, "tmp": cb.tmp_path}
        else:
            data = cb.buf.getvalue()
            self.inline_bytes += len(data)
            ch = {"data": data, "tmp": None}
        ch.update({"member": member, "name": name, "mtime": mtime, "size": cb.size, "status": None, "detail": None})
        self.children.append(ch)

    def add_stream(self, member: str, read: Callable[[int], bytes], mtime: float | None = None,
                   comp_size: int | None = None, declared: int | None = None, name: str | None = None):
        if declared is not None and comp_size is not None and declared > self.allowance(comp_size):
            # Decide from the header without decompressing (zip bombs).
            self.check_room()
            if declared > self.budget:
                self.set_status("limit", "max_expand_bytes reached")
                detail = f"member of {declared} bytes exceeds remaining max_expand_bytes budget"
            else:
                detail = (f"expansion ratio {declared / max(comp_size, 1):.0f}:1 exceeds "
                          f"{self.max_ratio:g}:1 (compressed {comp_size} -> {declared} bytes)")
            self.add_placeholder(member, "limit", detail, size=declared, mtime=mtime, name=name)
            return
        cb = self.new_buffer(comp_size)
        try:
            while True:
                b = read(READ_CHUNK)
                if not b:
                    break
                cb.write(b)
                if cb.exceeded:
                    break
        except BaseException:
            cb.abandon()
            raise
        self.commit_buffer(cb, member, mtime, name, comp_size, declared)

    def add_bytes(self, member: str, data: bytes, mtime: float | None = None, name: str | None = None):
        cb = self.new_buffer(None)
        cb.write(data)
        self.commit_buffer(cb, member, mtime, name)

    def add_file(self, member: str, path: str, mtime: float | None = None, name: str | None = None,
                 comp_size: int | None = None, declared: int | None = None):
        """Adopt an already-extracted file (from a CLI tool); the file is moved or read and removed."""
        self.check_room()
        size = os.path.getsize(path)
        allowance = self.allowance(comp_size)
        if size > allowance:
            if allowance >= self.budget:
                self.set_status("limit", "max_expand_bytes reached")
                detail = f"member of {size} bytes exceeds remaining max_expand_bytes budget"
            else:
                detail = (f"expansion ratio exceeds {self.max_ratio:g}:1 "
                          f"(compressed {comp_size} bytes, expands to {size} bytes)")
            self.add_placeholder(member, "limit", detail, size=declared or size, mtime=mtime, name=name)
            _rm(path)
            return
        member = clean_member_path(member) or "unnamed"
        name = name or member.rsplit("/", 1)[-1]
        self.budget -= size
        self.expanded += size
        if size <= INLINE_MAX and self.inline_bytes + size <= INLINE_TOTAL_MAX:
            with open(path, "rb") as fh:
                data = fh.read()
            _rm(path)
            self.inline_bytes += size
            ch = {"data": data, "tmp": None}
        else:
            fd, tmp = tempfile.mkstemp(prefix="m-", suffix=".bin", dir=self.tmp_dir)
            os.close(fd)
            shutil.move(path, tmp)
            ch = {"data": None, "tmp": tmp}
        ch.update({"member": member, "name": name, "mtime": mtime, "size": size, "status": None, "detail": None})
        self.children.append(ch)

    def snapshot(self):
        return (len(self.children), self.budget, self.inline_bytes, self.expanded, self.status, self.detail,
                dict(self.item_meta))

    def rollback(self, snap):
        n, self.budget, self.inline_bytes, self.expanded, self.status, self.detail, meta = snap
        for ch in self.children[n:]:
            if ch.get("tmp"):
                _rm(ch["tmp"])
        del self.children[n:]
        self.item_meta = meta

    def remove_member(self, member: str) -> bool:
        """Drop a placeholder (status set) for member so it can be re-added with content."""
        m = clean_member_path(member) or "unnamed"
        for i in range(len(self.children) - 1, -1, -1):
            ch = self.children[i]
            if ch["member"] == m and ch["status"] is not None:
                del self.children[i]
                return True
        return False

    def cleanup(self):
        for ch in self.children:
            if ch.get("tmp"):
                try:
                    os.remove(ch["tmp"])
                except OSError:
                    pass


# ======================================================================
# Source helpers
# ======================================================================
class Source:
    """A worker task's object: a real/temp file path or in-memory bytes."""

    def __init__(self, path: str | None = None, data: bytes | None = None):
        self.path = path
        self.data = data

    def open(self) -> BinaryIO:
        if self.data is not None:
            return io.BytesIO(self.data)
        return open(self.path, "rb")

    def size(self) -> int:
        return len(self.data) if self.data is not None else os.path.getsize(self.path)

    def bytes(self) -> bytes:
        if self.data is not None:
            return self.data
        with open(self.path, "rb") as f:
            return f.read()


def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def _ensure_path(src: Source, sink: ChildSink, suffix: str) -> tuple[str, bool]:
    """A real file path for tools/libraries that need one (in-memory data -> temp file)."""
    if src.path is not None:
        return src.path, False
    fd, p = tempfile.mkstemp(prefix="c-", suffix=suffix, dir=sink.tmp_dir)
    with os.fdopen(fd, "wb") as fh:
        fh.write(src.data)
    return p, True


def _dt_to_epoch(dt) -> float | None:
    try:
        if dt is None:
            return None
        if isinstance(dt, (int, float)):
            return float(dt)
        if hasattr(dt, "timestamp"):
            if dt.tzinfo is None:
                import calendar
                return float(calendar.timegm(dt.timetuple()))
            return dt.timestamp()
        if isinstance(dt, tuple):  # zip date_time (local time, no tz) -> treat as UTC
            import calendar
            return float(calendar.timegm(tuple(dt) + (0, 0, 0)))
    except Exception:
        return None
    return None


# ======================================================================
# ZIP
# ======================================================================
def expand_zip(src: Source, sink: ChildSink, name_filter: Callable[[str], bool] | None = None):
    retry: list = []   # members Python cannot decode (AES, Deflate64, PPMd, zstd...) -> 7-Zip CLI
    with src.open() as f, zipfile.ZipFile(f) as zf:
        infos = zf.infolist()
        good_pw: list[bytes] = []
        n_encrypted_fail = 0
        n_files = 0
        for info in infos:
            if info.is_dir():
                continue
            if name_filter and not name_filter(info.filename):
                continue
            n_files += 1
            mtime = _dt_to_epoch(info.date_time)
            name = info.filename
            if info.flag_bits & 0x1:
                if info.compress_type == 99:
                    sink.add_placeholder(name, "encrypted",
                                         "AES-encrypted zip entry" + ("" if sink.passwords else "; password required"),
                                         size=info.file_size, mtime=mtime)
                    retry.append(info)
                    n_encrypted_fail += 1
                    continue
                pws = good_pw + [p.encode("utf-8") for p in sink.passwords if p.encode("utf-8") not in good_pw]
                ok = False
                for pw in pws:
                    try:
                        with zf.open(info, pwd=pw) as m:
                            sink.add_stream(name, m.read, mtime, info.compress_size, info.file_size)
                        if pw not in good_pw:
                            good_pw.insert(0, pw)
                        ok = True
                        break
                    except LimitReached:
                        raise
                    except NotImplementedError:
                        _drop_last_if(sink, name)
                        retry.append(info)
                        break
                    except (RuntimeError, zipfile.BadZipFile, ValueError, OSError, EOFError, zlib_error()):
                        # wrong password (or check-byte false positive -> CRC error): drop partial child
                        _drop_last_if(sink, name)
                        continue
                if not ok:
                    n_encrypted_fail += 1
                    sink.add_placeholder(name, "encrypted",
                                         "password required" if not pws else "none of the supplied passwords worked",
                                         size=info.file_size, mtime=mtime)
                continue
            try:
                with zf.open(info) as m:
                    sink.add_stream(name, m.read, mtime, info.compress_size, info.file_size)
            except LimitReached:
                raise
            except NotImplementedError as e:
                _drop_last_if(sink, name)
                sink.add_placeholder(name, "unsupported", f"zip compression method not supported: {e}",
                                     size=info.file_size, mtime=mtime)
                retry.append(info)
            except Exception as e:
                _drop_last_if(sink, name)
                sink.add_placeholder(name, "corrupt", f"{type(e).__name__}: {e}", size=info.file_size, mtime=mtime)
    if retry:
        n_encrypted_fail -= _zip_cli_refill(src, sink, retry)
        if any(c["status"] == "unsupported" for c in sink.children) and not _tool_7z(sink):
            sink.set_status("unsupported", "some zip members use methods Python cannot decode - "
                            + archivetools.INSTALL_HINT_7Z)
    if n_files and n_encrypted_fail == n_files:
        sink.set_status("encrypted", "archive members are encrypted; no valid password")


def _tool_7z(sink: ChildSink):
    if not sink.use_tools:
        return None
    return archivetools.find_7z()


def _zip_cli_refill(src: Source, sink: ChildSink, infos: list) -> int:
    """Re-extract zip members Python could not decode with 7-Zip; returns number of encrypted ones recovered."""
    z = _tool_7z(sink)
    if not z:
        return 0
    path, own = _ensure_path(src, sink, ".zip")
    recovered = 0
    try:
        plan = [{"Path": i.filename, "Size": str(i.file_size), "Packed Size": str(i.compress_size),
                 "CRC": f"{i.CRC:08X}" if i.compress_type != 99 else "",  # AE-2 stores no CRC
                 "Encrypted": "+" if i.flag_bits & 1 else "-",
                 "_mtime": _dt_to_epoch(i.date_time)} for i in infos]
        for e in plan:
            sink.remove_member(e["Path"])
        left = _cli_extract_plan(z["path"], path, sink, plan, include=[e["Path"] for e in plan])
        recovered = sum(1 for e in plan if e["Encrypted"] == "+" and e not in left)
        for e in left:
            enc = e["Encrypted"] == "+"
            sink.add_placeholder(e["Path"], "encrypted" if enc else "corrupt",
                                 ("none of the supplied passwords worked" if sink.passwords else "password required")
                                 if enc else ("7-Zip could not extract member: " + e.get("_err", "")[:200]),
                                 size=int(e["Size"]), mtime=e["_mtime"])
    finally:
        if own:
            _rm(path)
    return recovered


def zlib_error():
    import zlib
    return zlib.error


def _drop_last_if(sink: ChildSink, member: str):
    m = clean_member_path(member)
    if sink.children and sink.children[-1]["member"] == m and sink.children[-1]["status"] is None:
        ch = sink.children.pop()
        sink.budget += ch["size"] or 0
        sink.expanded -= ch["size"] or 0
        if ch.get("data") is not None:
            sink.inline_bytes -= len(ch["data"])
        if ch.get("tmp"):
            try:
                os.remove(ch["tmp"])
            except OSError:
                pass


def expand_office(src: Source, sink: ChildSink, outer_name: str = ""):
    """Embedded objects of documents. OOXML: */embeddings/* parts; other families (legacy OLE Office, RTF,
    OneNote, CHM, webarchive, iWork) via analyser/extract/formats/embedded.py."""
    with src.open() as f:
        head = f.read(4096)
    if head[:4] == b"ITSF":                                   # CHM: topic pages via 7-Zip
        expand_7zcli(src, sink, outer_name or "help.chm", fmt="CHM")
        bad = [c for c in sink.children if c.get("status") == "corrupt"]
        if bad and all(c["member"].lstrip("/").startswith(("#", "$", "::")) or not c.get("size") for c in bad):
            sink.children = [c for c in sink.children if c not in bad]   # CHM-internal index streams only
            if sink.status == "corrupt":
                sink.status, sink.detail = None, None
        return
    if head[:2] == b"PK":
        try:
            with src.open() as f, zipfile.ZipFile(f) as z:
                names = z.namelist()
        except zipfile.BadZipFile:
            names = []
        if any(n.startswith("Index/") or n in ("index.xml", "index.apxl", "index.xml.gz", "index.apxl.gz")
               for n in names):                               # Apple iWork: media + preview
            expand_zip(src, sink, lambda n: n.startswith(("Data/", "QuickLook/Preview")) or n == "preview.pdf")
            return

        def flt(n: str) -> bool:
            low = n.lower()
            return "/embeddings/" in low or low.rsplit("/", 1)[-1].startswith("oleobject")
        expand_zip(src, sink, flt)
        return
    from analyser.extract.formats import embedded
    data = src.bytes()
    if head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        gen = embedded.ole_children(data)
    elif head.lstrip()[:5] == b"{\\rtf":
        gen = embedded.rtf_children(data)
    elif head[:16] in (bytes.fromhex("e4525c7b8cd8a74daeb15378d02996d3"),):
        gen = embedded.onenote_children(data)
    elif head.startswith(b"bplist"):
        gen = embedded.webarchive_children(data)
    else:
        return
    for member, payload, name in gen:
        if not sink.check_room():
            break
        sink.add_bytes(member, payload, None, name=name)


# ======================================================================
# 7z
# ======================================================================
def expand_7z(src: Source, sink: ChildSink):
    import py7zr
    from py7zr import io as p7io

    class _IO(p7io.Py7zIO):
        def __init__(self, cb: ChildBuffer):
            self.cb = cb

        def write(self, s):
            return self.cb.write(s)

        def read(self, size=None):
            return b""

        def seek(self, offset, whence=0):
            return 0

        def flush(self):
            pass

        def size(self):
            return self.cb.size

    class _Factory(p7io.WriterFactory):
        def __init__(self, comp_of):
            self.buffers: dict[str, ChildBuffer] = {}
            self.comp_of = comp_of

        def create(self, filename):
            if len(sink.children) + len(self.buffers) >= sink.max_members:
                sink.set_status("limit", f"max_members ({sink.max_members}) reached; remaining members skipped")
                raise LimitReached()
            cb = sink.new_buffer(self.comp_of.get(filename))
            self.buffers[filename] = cb
            return _IO(cb)

    def _open(pw):
        f = src.open()
        try:
            return py7zr.SevenZipFile(f, "r", password=pw), f
        except Exception:
            f.close()
            raise

    candidates: list[str | None] = [None] + sink.passwords
    # First, list (works without password unless the header is encrypted).
    z = None
    infos = None
    list_err = None
    for pw in candidates:
        try:
            z, fh = _open(pw)
            infos = z.list()
            needs_pw = z.needs_password()
            z.close()
            fh.close()
            break
        except Exception as e:
            list_err = e
            z = None
            continue
    if infos is None:
        msg = f"{type(list_err).__name__}: {list_err}" if list_err else "cannot open"
        if "password" in msg.lower() or "encrypt" in msg.lower() or sink.passwords or _looks_pw_error(list_err):
            sink.set_status("encrypted", "7z header is encrypted; no valid password")
            return
        raise list_err  # corrupt
    files = [i for i in infos if not i.is_directory]
    meta = {i.filename: i for i in files}
    total_comp = src.size()
    total_uncomp = sum((i.uncompressed or 0) for i in files) or 1
    # Per-member compressed size is unknown in solid archives: apportion the archive size.
    comp_of = {i.filename: (i.compressed if i.compressed else max(1, int(total_comp * (i.uncompressed or 0) / total_uncomp)))
               for i in files}
    pw_list = ([None] if not needs_pw else []) + sink.passwords
    if needs_pw and not sink.passwords:
        sink.set_status("encrypted", "password required")
        for i in files:
            sink.add_placeholder(i.filename, "encrypted", "password required", size=i.uncompressed,
                                 mtime=_dt_to_epoch(i.creationtime))
        return
    last_err = None
    for pw in pw_list:
        start_n = len(sink.children)
        start_budget, start_inline, start_exp = sink.budget, sink.inline_bytes, sink.expanded
        fac = _Factory(comp_of)
        try:
            z, fh = _open(pw)
            try:
                z.extract(factory=fac)
            finally:
                z.close()
                fh.close()
            for fname, cb in fac.buffers.items():
                i = meta.get(fname)
                sink.commit_buffer(cb, fname, _dt_to_epoch(getattr(i, "creationtime", None)),
                                   comp_size=comp_of.get(fname), declared=getattr(i, "uncompressed", None))
            done = set(fac.buffers)
            for i in files:  # members the factory never saw (e.g. empty files)
                if i.filename not in done:
                    sink.add_bytes(i.filename, b"", _dt_to_epoch(i.creationtime))
            return
        except LimitReached:
            # raised by _Factory.create: every buffer created so far is complete
            for fname, cb in fac.buffers.items():
                i = meta.get(fname)
                sink.commit_buffer(cb, fname, _dt_to_epoch(getattr(i, "creationtime", None)),
                                   comp_size=comp_of.get(fname), declared=getattr(i, "uncompressed", None))
            return
        except Exception as e:
            last_err = e
            for cb in fac.buffers.values():
                cb.abandon()
            del sink.children[start_n:]
            sink.budget, sink.inline_bytes, sink.expanded = start_budget, start_inline, start_exp
            continue
    if needs_pw:
        sink.set_status("encrypted", "none of the supplied passwords worked")
        for i in files:
            sink.add_placeholder(i.filename, "encrypted", "none of the supplied passwords worked",
                                 size=i.uncompressed, mtime=_dt_to_epoch(i.creationtime))
        return
    raise last_err


def _looks_pw_error(e) -> bool:
    n = type(e).__name__.lower()
    return "password" in n or "crypt" in n


# ======================================================================
# RAR (rarfile + UnRAR / 7-Zip / unar / bsdtar)
# ======================================================================
_RAR_PART = re.compile(r"^(.*)\.part(\d+)\.rar$", re.I)
_RAR_OLD = re.compile(r"^(.*)\.[rs]\d\d$", re.I)


def rar_first_volume(name: str) -> str | None:
    base = os.path.basename(name.replace("\\", "/"))
    m = _RAR_PART.match(base)
    if m:
        return f"{m.group(1)}.part{'1'.zfill(len(m.group(2)))}.rar"
    m = _RAR_OLD.match(base)
    if m:
        return m.group(1) + ".rar"
    return None


def expand_rar(src: Source, sink: ChildSink, outer_name: str = ""):
    try:
        import rarfile
    except ImportError:
        rarfile = None
    z = _tool_7z(sink)
    if rarfile is None:
        if z and z["rar"]:
            return expand_7zcli(src, sink, outer_name, fmt="RAR")
        sink.set_status("unsupported", "RAR: " + archivetools.INSTALL_HINT_RAR)
        return
    if src.path is not None:
        path, tdir = src.path, None
    else:
        # keep the original file name: rarfile derives volume names from it
        tdir = tempfile.mkdtemp(prefix="rar-", dir=sink.tmp_dir)
        nm = safe_name(os.path.basename(outer_name.replace("\\", "/")) or "archive.rar")
        path = os.path.join(tdir, nm if nm.lower().endswith(".rar") else nm + ".rar")
        with open(path, "wb") as fh:
            fh.write(src.data)
    try:
        _expand_rar_path(rarfile, path, sink, outer_name, in_memory=tdir is not None)
    finally:
        if tdir:
            shutil.rmtree(tdir, ignore_errors=True)


def _expand_rar_path(rarfile, path: str, sink: ChildSink, outer_name: str, in_memory: bool):
    backend = archivetools.configure_rarfile(rarfile) if sink.use_tools else None
    try:
        rf = rarfile.RarFile(path)
    except rarfile.NeedFirstVolume as e:
        # a later volume of a multi-volume set: expanded once, via its first volume
        first = rar_first_volume(outer_name)
        sink.item_meta["rar_volume_of"] = first or "(first volume of this set)"
        vol = e.args[1] if len(e.args) > 1 and isinstance(e.args[1], int) else None
        if vol is not None:
            sink.item_meta["rar_volume"] = vol + 1
        return
    with rf:
        hdr_pw = None
        if rf.needs_password() and not rf.infolist():
            # encrypted headers: the file list itself needs the password
            for pw in sink.passwords:
                try:
                    rf.setpassword(pw)
                    if rf.infolist():
                        hdr_pw = pw
                        break
                except Exception:
                    continue
            if hdr_pw is None:
                sink.item_meta["rar_header_encrypted"] = True
                sink.set_status("encrypted", "RAR headers are encrypted; " +
                                ("none of the supplied passwords worked" if sink.passwords else "password required"))
                return
            sink.item_meta["rar_header_encrypted"] = True
        try:
            vols = rf.volumelist()
        except Exception:
            vols = [path]
        if len(vols) > 1:
            sink.item_meta["rar_volumes"] = [os.path.basename(v) for v in vols]
        solid = bool(rf.is_solid()) if hasattr(rf, "is_solid") else False
        if solid:
            sink.item_meta["rar_solid"] = True
        infos = []
        for info in rf.infolist():
            if info.is_dir():
                continue
            mtime = _dt_to_epoch(info.mtime) if getattr(info, "mtime", None) else _dt_to_epoch(info.date_time)
            if (hasattr(info, "is_symlink") and info.is_symlink()) or getattr(info, "file_redir", None):
                redir = getattr(info, "file_redir", None)
                target = redir[2] if isinstance(redir, tuple) and len(redir) > 2 else "?"
                sink.add_placeholder(info.filename, "unsupported", f"link entry -> {target} (not followed)",
                                     size=0, mtime=mtime)
                continue
            infos.append((info, mtime))
        if not infos:
            return
        if backend is None:
            sink.set_status("unsupported", "no RAR extraction tool found - " + archivetools.INSTALL_HINT_RAR)
            for info, mtime in infos:
                sink.add_placeholder(info.filename, "unsupported", "RAR extraction tool missing (install 7-Zip)",
                                     size=info.file_size, mtime=mtime)
            return
        sink.item_meta["rar_backend"] = backend[0]
        todo = infos
        # Bulk extraction (one tool run for the whole set): required for solid archives, much faster for
        # many members. Used only when the declared sizes pass the guards; otherwise stream per member.
        total = sum(i.file_size or 0 for i, _ in infos)
        fits = (len(sink.children) + len(infos) <= sink.max_members and total <= sink.budget and
                all((i.file_size or 0) <= sink.allowance(i.compress_size) for i, _ in infos))
        if fits and not in_memory_multivol(in_memory, vols):
            todo = _rar_bulk(rf, path, sink, infos, hdr_pw)
        _rar_per_member(rf, sink, todo, hdr_pw, solid)


def in_memory_multivol(in_memory: bool, vols: list) -> bool:
    return in_memory and len(vols) > 1


def _crc_file(p: str) -> int:
    import zlib
    c = 0
    with open(p, "rb") as fh:
        while True:
            b = fh.read(READ_CHUNK)
            if not b:
                break
            c = zlib.crc32(b, c)
    return c & 0xFFFFFFFF


def _rar_bulk(rf, path: str, sink: ChildSink, infos: list, hdr_pw: str | None) -> list:
    any_pw = any(i.needs_password() for i, _ in infos)
    if hdr_pw is not None:
        cands = [hdr_pw] + [p for p in sink.passwords if p != hdr_pw]
    elif any_pw:
        cands = list(sink.passwords)
        if not all(i.needs_password() for i, _ in infos):
            cands = [None] + cands
    else:
        cands = [None]
    remaining = list(infos)
    for kind, exe in archivetools.rar_backends():
        if not remaining:
            break
        if kind == "bsdtar" and (any_pw or hdr_pw):
            continue
        for pw in cands:
            if not remaining:
                break
            if any_pw and pw is None and all(i.needs_password() for i, _ in remaining):
                continue
            out = tempfile.mkdtemp(prefix="rar-", dir=sink.tmp_dir)
            try:
                rc, msg = archivetools.extract_rar_cli(kind, exe, path, out, pw)
                left = []
                for info, mtime in remaining:
                    fp = _find_extracted(out, info.filename)
                    ok = fp is not None and os.path.getsize(fp) == (info.file_size or 0)
                    if ok and info.needs_password() and rc != 0:
                        ok = False
                    if ok and getattr(info, "CRC", None) is not None and info.CRC and (info.file_size or 0):
                        ok = _crc_file(fp) == (info.CRC & 0xFFFFFFFF)
                    if ok:
                        sink.add_file(info.filename, fp, mtime, comp_size=info.compress_size,
                                      declared=info.file_size)
                    else:
                        left.append((info, mtime))
                remaining = left
            finally:
                shutil.rmtree(out, ignore_errors=True)
    return remaining


def _find_extracted(root: str, member: str) -> str | None:
    parts = [x for x in member.replace("\\", "/").split("/") if x not in ("", ".", "..")]
    if not parts:
        return None
    cands = [os.path.join(root, *parts)]
    if os.name == "nt":  # tools replace characters Windows forbids
        cands.append(os.path.join(root, *[re.sub(r'[<>:"|?*]', "_", x) for x in parts]))
    rr = os.path.realpath(root)
    for c in cands:
        if os.path.isfile(c) and os.path.realpath(c).startswith(rr):
            return c
    return None


def _rar_per_member(rf, sink: ChildSink, infos: list, hdr_pw: str | None, solid: bool):
    import rarfile
    for info, mtime in infos:
        if info.needs_password():
            pws = ([hdr_pw] if hdr_pw else []) + [p for p in sink.passwords if p != hdr_pw]
            if not pws:
                sink.set_status("encrypted", "password required")
                sink.add_placeholder(info.filename, "encrypted", "password required", size=info.file_size,
                                     mtime=mtime)
                continue
        else:
            pws = [hdr_pw] if hdr_pw else [None]
        ok, last = False, None
        for pw in pws:
            try:
                with rf.open(info, pwd=pw) as m:
                    sink.add_stream(info.filename, m.read, mtime, info.compress_size, info.file_size)
                ok = True
                break
            except LimitReached:
                raise
            except Exception as e:
                last = e
                _drop_last_if(sink, info.filename)
        if ok:
            continue
        if info.needs_password():
            st, det = "encrypted", "none of the supplied passwords worked"
            sink.set_status("encrypted", "some members are encrypted; no valid password")
        else:
            st = "corrupt"
            det = f"{type(last).__name__}: {str(last)[:200]}"
            if isinstance(last, (rarfile.RarCannotExec,)):
                st, det = "unsupported", "RAR tool failed: " + archivetools.INSTALL_HINT_RAR
            elif solid:
                det = "solid RAR member could not be extracted (" + det + ")"
            if isinstance(last, FileNotFoundError) or "volume" in str(last).lower():
                missing = os.path.basename(getattr(last, "filename", None) or "") or "?"
                det = f"next volume of the multi-volume set is missing ({missing})"
            sink.set_status(st, det)
        sink.add_placeholder(info.filename, st, det, size=info.file_size, mtime=mtime)


# ======================================================================
# Generic 7-Zip CLI expander (cab, iso, arj, lzh, wim, dmg, xar, cpio, ar/deb, rpm, .Z,
# split archives, and any archive the Python libraries cannot open)
# ======================================================================
_FMT_NAMES = {"cab": "CAB", "iso": "ISO", "arj": "ARJ", "lzh": "LZH/LHA", "wim": "WIM", "dmg": "DMG",
              "xar": "XAR", "cpio": "CPIO", "ar": "AR/DEB", "rpm": "RPM", "z": "Unix compress (.Z)",
              "split": "split archive"}


def expand_7zcli(src: Source, sink: ChildSink, outer_name: str, fmt: str | None = None):
    z = _tool_7z(sink)
    label = fmt or "this archive format"
    if not z:
        sink.set_status("unsupported", f"{label} needs an external tool - {archivetools.INSTALL_HINT_7Z}")
        return
    path, own = _ensure_path(src, sink, os.path.splitext(outer_name)[1] or ".bin")
    try:
        exe = z["path"]
        entries = arch = None
        hdr_pw = None
        for pw in [None] + sink.passwords:
            try:
                arch, entries = archivetools.list_7z(exe, path, pw)
                hdr_pw = pw
                break
            except archivetools.WrongPassword:
                continue
        if entries is None:
            sink.item_meta["header_encrypted"] = True
            sink.set_status("encrypted", "archive headers are encrypted; " +
                            ("none of the supplied passwords worked" if sink.passwords else "password required"))
            return
        if arch.get("Type"):
            sink.item_meta["archive_type"] = arch.get("Type")
        sink.item_meta["expanded_with"] = f"7-Zip {z.get('version') or ''}".strip()
        plan, exclude = [], []
        budget = sink.budget
        for e in entries:
            if archivetools.is_dir_entry(e):
                continue
            member = e["Path"].replace("\\", "/")
            size = int(e.get("Size") or 0)
            comp = int(e.get("Packed Size") or 0) or None
            e["_mtime"] = _parse_7z_time(e.get("Modified"))
            if len(sink.children) + len(plan) >= sink.max_members:
                sink.set_status("limit", f"max_members ({sink.max_members}) reached; remaining members skipped")
                break
            allowance = min(budget, max(int(sink.max_ratio * comp), sink.ratio_min)) \
                if (comp and sink.max_ratio > 0) else budget
            if size > allowance:
                exclude.append(e["Path"])
                if size > budget:
                    sink.set_status("limit", "max_expand_bytes reached")
                    det = f"member of {size} bytes exceeds remaining max_expand_bytes budget"
                else:
                    det = f"expansion ratio exceeds {sink.max_ratio:g}:1 (compressed {comp} -> {size} bytes)"
                sink.add_placeholder(member, "limit", det, size=size, mtime=e["_mtime"])
                continue
            budget -= size
            plan.append(e)
        if len(plan) < len([x for x in entries if not archivetools.is_dir_entry(x)]):
            planned = {id(x) for x in plan}
            exclude = [x["Path"] for x in entries if not archivetools.is_dir_entry(x) and id(x) not in planned]
        left = _cli_extract_plan(exe, path, sink, plan, exclude=exclude, first_pw=hdr_pw)
        n_enc = 0
        for e in left:
            enc = e.get("Encrypted") == "+"
            n_enc += enc
            sink.add_placeholder(e["Path"], "encrypted" if enc else "corrupt",
                                 ("none of the supplied passwords worked" if sink.passwords else "password required")
                                 if enc else "7-Zip could not extract member: " + (e.get("_err") or "")[:200],
                                 size=int(e.get("Size") or 0), mtime=e.get("_mtime"))
        if n_enc and n_enc == len(plan):
            sink.set_status("encrypted", "archive members are encrypted; no valid password")
        elif left:
            sink.set_status("corrupt" if not n_enc else "encrypted", f"{len(left)} member(s) could not be extracted")
    finally:
        if own:
            _rm(path)


def _parse_7z_time(v: str | None) -> float | None:
    if not v:
        return None
    try:
        import calendar
        d = time.strptime(v.split(".")[0], "%Y-%m-%d %H:%M:%S")
        return float(calendar.timegm(d))
    except Exception:
        return None


def _cli_extract_plan(exe: str, path: str, sink: ChildSink, plan: list[dict], exclude: list[str] | None = None,
                      include: list[str] | None = None, first_pw: str | None = None) -> list[dict]:
    """Extract planned entries with 7-Zip, trying passwords; adopt verified files; return the failures."""
    if not plan:
        return []
    enc = any(e.get("Encrypted") == "+" for e in plan)
    cands: list = [first_pw] if first_pw is not None else [None]
    if enc:
        cands += [p for p in sink.passwords if p not in cands]
    remaining = list(plan)
    for pw in cands:
        if not remaining:
            break
        if pw is None and enc and all(e.get("Encrypted") == "+" for e in remaining):
            if sink.passwords:
                continue
        out = tempfile.mkdtemp(prefix="7z-", dir=sink.tmp_dir)
        try:
            rc, msg = archivetools.extract_7z(exe, path, out, pw, exclude=exclude, include=include)
            err = " ".join(ln.strip() for ln in msg.splitlines() if "ERROR" in ln.upper())[:300]
            left = []
            for e in remaining:
                fp = _find_extracted(out, e["Path"])
                size = int(e.get("Size") or 0)
                ok = fp is not None and os.path.getsize(fp) == size
                if ok and e.get("Encrypted") == "+" and rc != 0:
                    ok = False
                crc = (e.get("CRC") or "").strip()
                if ok and size and re.fullmatch(r"[0-9A-Fa-f]{8}", crc):
                    ok = _crc_file(fp) == int(crc, 16)
                if ok:
                    sink.add_file(e["Path"], fp, e.get("_mtime"), comp_size=int(e.get("Packed Size") or 0) or None,
                                  declared=size)
                else:
                    e["_err"] = err or (f"7z exit code {rc}" if rc else "member not produced")
                    left.append(e)
            remaining = left
        finally:
            shutil.rmtree(out, ignore_errors=True)
    return remaining


# ======================================================================
# TAR / single-file compressors
# ======================================================================
_DECOMP = {"gzip": gzip.GzipFile, "bzip2": bz2.BZ2File, "xz": lzma.LZMAFile}


def _is_tar_header(head: bytes) -> bool:
    return len(head) >= 262 and head[257:262] == b"ustar"


def expand_tar(src: Source, sink: ChildSink):
    total_comp = src.size()
    with src.open() as f, tarfile.open(fileobj=f, mode="r:*") as tf:
        _tar_members(tf, sink, total_comp)


def _tar_members(tf, sink: ChildSink, total_comp: int):
    produced = 0
    # whole-archive ratio guard (a tar's compression layer is shared by all members)
    limit_total = (max(int(sink.max_ratio * max(total_comp, 1)), sink.ratio_min)
                   if sink.max_ratio > 0 else None)
    for ti in tf:
        if not ti.isfile():
            continue
        if limit_total is not None and produced + ti.size > limit_total:
            sink.add_placeholder(ti.name, "limit",
                                 f"archive expansion ratio exceeds {sink.max_ratio:g}:1 "
                                 f"(archive {total_comp} bytes)", size=ti.size, mtime=float(ti.mtime))
            sink.set_status("limit", f"expansion ratio exceeds {sink.max_ratio:g}:1")
            continue
        m = tf.extractfile(ti)
        if m is None:
            continue
        sink.add_stream(ti.name, m.read, float(ti.mtime), comp_size=None, declared=ti.size)
        produced += ti.size


def expand_zstd(src: Source, sink: ChildSink, outer_name: str):
    import zstandard
    total_comp = src.size()

    def reader(f):
        return zstandard.ZstdDecompressor().stream_reader(f, read_across_frames=True)
    with src.open() as f:
        r = reader(f)
        peek = r.read(512)
    if _is_tar_header(peek):
        sink.item_meta["compressed_tar"] = "zstd"
        with src.open() as f:
            r = reader(f)
            with tarfile.open(fileobj=r, mode="r|") as tf:
                _tar_members(tf, sink, total_comp)
        return
    base = os.path.basename(outer_name.replace("\\", "/")) or "data"
    low = base.lower()
    for suf, rep in ((".tzst", ".tar"), (".tar.zst", ".tar"), (".zstd", ""), (".zst", "")):
        if low.endswith(suf):
            base = base[: len(base) - len(suf)] + rep
            break
    else:
        base += ".out"
    with src.open() as f:
        r = reader(f)
        sink.add_stream(base or "data", r.read, None, comp_size=total_comp)


def _gzip_header_name(head: bytes) -> tuple[str | None, float | None]:
    try:
        if head[:2] != b"\x1f\x8b":
            return None, None
        flg = head[3]
        mtime = struct.unpack("<I", head[4:8])[0] or None
        pos = 10
        if flg & 4:
            xlen = struct.unpack("<H", head[pos:pos + 2])[0]
            pos += 2 + xlen
        name = None
        if flg & 8:
            end = head.index(b"\x00", pos)
            name = head[pos:end].decode("latin-1")
        return name, (float(mtime) if mtime else None)
    except Exception:
        return None, None


def expand_compressed(src: Source, sink: ChildSink, kind: str, outer_name: str):
    total_comp = src.size()
    with src.open() as f:
        head = f.read(4096)
    with src.open() as f:
        d = _DECOMP[kind](fileobj=f) if kind == "gzip" else _DECOMP[kind](f)   # BZ2File has no fileobj=
        try:
            peek = d.read(512)
        except Exception:
            raise
        if _is_tar_header(peek):
            d.close()
            sink.item_meta["compressed_tar"] = kind   # phone dumps as .tar.gz / .tar.xz: platform detection runs
            return expand_tar(src, sink)
    base = outer_name
    low = base.lower()
    for suf, rep in ((".tgz", ".tar"), (".tbz2", ".tar"), (".tbz", ".tar"), (".txz", ".tar"),
                     (".gz", ""), (".gzip", ""), (".bz2", ""), (".bzip2", ""), (".xz", ""), (".z", "")):
        if low.endswith(suf):
            base = base[: len(base) - len(suf)] + rep
            break
    else:
        base = base + ".out"
    mtime = None
    if kind == "gzip":
        hname, mtime = _gzip_header_name(head)
        if hname:
            base = hname.replace("\\", "/").rsplit("/", 1)[-1] or base
    with src.open() as f:
        d = _DECOMP[kind](fileobj=f) if kind == "gzip" else _DECOMP[kind](f)   # BZ2File has no fileobj=
        with d:
            sink.add_stream(base or "data", d.read, mtime, comp_size=total_comp)


# ======================================================================
# Mail: mbox, eml, msg, pst
# ======================================================================
def _decode_header(v) -> str:
    if v is None:
        return ""
    try:
        return str(email.header.make_header(email.header.decode_header(str(v))))
    except Exception:
        return str(v)


def _subject_of(raw_head: bytes) -> str:
    try:
        h = BytesHeaderParser(policy=email.policy.compat32).parsebytes(raw_head)
        return _decode_header(h.get("Subject", "")).strip()
    except Exception:
        return ""


def _email_date(raw_head: bytes) -> float | None:
    try:
        h = BytesHeaderParser(policy=email.policy.compat32).parsebytes(raw_head)
        d = h.get("Date")
        if d:
            return email.utils.parsedate_to_datetime(str(d)).timestamp()
    except Exception:
        pass
    return None


def _msg_name(idx: int, subject: str) -> str:
    subj = safe_name(subject, 80) if subject else "(no subject)"
    if subj == "unnamed":
        subj = "(no subject)"
    return f"{idx:04d} {subj}.eml"


_FROM_STRICT = re.compile(rb"^From \S*\s.*\d{1,2}:\d{2}.*\d{4}")
_CLEN = re.compile(rb"^content-length:\s*(\d+)\s*$", re.I)


def _is_sep(line: bytes, prev_blank: bool) -> bool:
    if not line.startswith(b"From "):
        return False
    return prev_blank or bool(_FROM_STRICT.match(line))


def _from_line_time(line: bytes) -> float | None:
    try:
        parts = line.decode("latin-1").split(None, 2)
        if len(parts) == 3:
            d = email.utils.parsedate_to_datetime(parts[2].strip())
            return d.timestamp()
    except Exception:
        pass
    return None


def expand_mbox(src: Source, sink: ChildSink):
    """Stream an mbox (mboxo / mboxrd / mboxcl / mboxcl2, Thunderbird, Apple Mail 'mbox').

    Messages are split on 'From ' separator lines (preceded by a blank line, or a strict
    asctime-style From line). If a message carries a Content-Length header whose value
    lands exactly on the next separator / EOF, the body is copied verbatim (mboxcl/cl2),
    so unescaped 'From ' lines inside bodies do not split messages. '>From ' quoting
    (mboxo/mboxrd) is undone. Never reads the whole file into memory.
    """
    idx = 0
    with src.open() as f:
        cur: ChildBuffer | None = None
        head = bytearray()
        sep_time: float | None = None
        state = {"in_head": False}

        def finish():
            nonlocal cur, head
            if cur is None:
                return
            name = _msg_name(idx, _subject_of(bytes(head)))
            sink.commit_buffer(cur, name, _email_date(bytes(head)) or sep_time, name=name)
            cur = None
            head = bytearray()

        def start(from_line: bytes | None):
            nonlocal cur, idx, sep_time
            finish()
            idx += 1
            cur = sink.new_buffer(None)
            sep_time = _from_line_time(from_line) if from_line else None
            state["in_head"] = True

        line = f.readline()
        if line.startswith(b"\xef\xbb\xbf"):
            line = line[3:]
        while line and not line.strip():
            line = f.readline()
        prev_blank = True
        while line:
            if _is_sep(line, prev_blank):
                start(line)
                prev_blank = False
                line = f.readline()
                continue
            if cur is None:  # content before the first separator: treat as a message
                start(None)
            if state["in_head"]:
                if len(head) < 262144:
                    head += line
                cur.write(line)
                if line in (b"\n", b"\r\n") or len(head) >= 262144:
                    state["in_head"] = False
                    clen = _content_length(bytes(head))
                    if clen is not None and _cl_body(f, cur, clen):
                        prev_blank = True
                        line = f.readline()
                        while line in (b"\n", b"\r\n"):
                            line = f.readline()
                        continue
                prev_blank = line in (b"\n", b"\r\n")
                line = f.readline()
                continue
            if line.startswith(b">") and line.lstrip(b">").startswith(b"From "):
                line = line[1:]
            cur.write(line)
            prev_blank = line in (b"\n", b"\r\n")
            line = f.readline()
        finish()
    from analyser.extract.mailformats.recon import reconciliation
    sink.item_meta["mail_reconciliation"] = reconciliation(
        "none (mbox has no index; separators counted)", None, idx, 0, {"separators_found": idx})


def _content_length(head: bytes) -> int | None:
    for ln in head.splitlines():
        m = _CLEN.match(ln.strip(b"\r"))
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                return None
    return None


def _cl_body(f, cur: ChildBuffer, clen: int) -> bool:
    """mboxcl(2): copy exactly clen body bytes if they end on a message boundary; else rewind."""
    try:
        pos = f.tell()
        f.seek(0, io.SEEK_END)
        if pos + clen > f.tell():
            f.seek(pos)
            return False
        f.seek(pos + clen)
        nxt = f.readline()
        while nxt in (b"\n", b"\r\n"):
            nxt = f.readline()
        if nxt and not nxt.startswith(b"From "):
            f.seek(pos)
            return False
        f.seek(pos)
        left = clen
        while left > 0:
            b = f.read(min(READ_CHUNK, left))
            if not b:
                break
            cur.write(b)
            left -= len(b)
        return True
    except (OSError, ValueError):
        return False


def _uniq_namer():
    seen: dict[str, int] = {}

    def uniq(n: str) -> str:
        n = safe_name((n or "attachment").replace("\\", "/").rsplit("/", 1)[-1])
        key = n.lower()
        if key in seen:
            seen[key] += 1
            root, dot, ext = n.rpartition(".")
            n = f"{root} ({seen[key]}).{ext}" if dot else f"{n} ({seen[key]})"
        else:
            seen[key] = 1
        return n
    return uniq


def expand_eml(src: Source, sink: ChildSink):
    """Attachments of an RFC 822 message (mailformats.mime walker): MIME attachments, attached messages
    (.eml), TNEF (winmail.dat) contents, uuencode / yEnc files, S/MIME-wrapped content, calendar invites."""
    from analyser.extract.mailformats.mime import walk
    pm = walk(src.bytes())
    uniq = _uniq_namer()
    for name, data in pm.messages:
        sink.add_bytes(uniq(name), data)
    for a in pm.attachments:
        sink.add_bytes(uniq(a.name), a.data)
    if pm.formats:
        sink.item_meta["mail_formats"] = sorted(set(pm.formats))


def expand_msg(src: Source, sink: ChildSink):
    """Attachments of an Outlook .msg/.oft (own MS-OXMSG parser): files, embedded items (as .eml/.ics/.vcf),
    OLE objects (as compound files / packaged files); by-reference links recorded as placeholders."""
    from analyser.extract.mailformats.msg import parse_msg
    m = parse_msg(src.bytes())
    _emit_mapi_attachments(m, sink)


def _emit_mapi_attachments(m, sink: ChildSink):
    from analyser.extract.mailformats.msg import attachments_for_mime
    uniq = _uniq_namer()
    atts, notes = attachments_for_mime(m)
    for name, data, _mime, _cid in atts:
        sink.add_bytes(uniq(name), data)
    for a in m.attachments:
        if a.embedded is None and a.data is None:
            sink.add_placeholder(uniq(a.name), "unsupported", a.note or "attachment without content")
    if notes:
        sink.item_meta["attachment_notes"] = notes[:100]


def expand_tnef(src: Source, sink: ChildSink):
    from analyser.extract.mailformats.tnef import parse_tnef
    _emit_mapi_attachments(parse_tnef(src.bytes()), sink)


def expand_p7m(src: Source, sink: ChildSink, outer_name: str = ""):
    """CMS signed data: the signed content becomes the child (name without the .p7m suffix)."""
    from analyser.extract.mailformats import smime
    info = smime.parse_cms(src.bytes())
    content = info.get("content")
    sink.item_meta["security"] = [smime.summary(info)]
    if content is None:
        return
    base = os.path.basename(outer_name.replace("\\", "/")) or "content"
    name = base[:-4] if base.lower().endswith((".p7m", ".p7s", ".p7z")) else base + ".content"
    if "." not in name:
        name += ".bin"
    sink.add_bytes(safe_name(name), content)


def _buffer(src: Source):
    """mmap of a file source (or the bytes) for large binary stores."""
    import mmap
    if src.data is not None:
        return src.data, None
    fh = open(src.path, "rb")
    try:
        return mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ), fh
    except ValueError:  # empty file
        fh.close()
        return b"", None


def expand_dbx(src: Source, sink: ChildSink):
    from analyser.extract.mailformats import dbx
    from analyser.extract.mailformats.recon import reconciliation
    buf, fh = _buffer(src)
    try:
        st = dbx.parse_store(buf)
        if st["kind"] == "folders":
            sink.item_meta.update({"mail_store": "Outlook Express Folders.dbx", "dbx_folders": st["folders"][:2000],
                                   "support_level": "full",
                                   "support_note": "folder tree of the Outlook Express store (no messages)"})
            return
        n_ok = 0
        for i, (info, raw) in enumerate(st["messages"], 1):
            subj = info.get("subject") or _subject_of(raw[:65536].split(b"\r\n\r\n", 1)[0])
            nm = _msg_name(i, subj)
            rec = info.get("received") or info.get("created")
            if not raw:
                sink.add_placeholder(nm, "corrupt", "DBX index entry without message data")
                continue
            hdr = (f"X-Analyser-Source: Outlook Express DBX message\r\n"
                   f"X-Analyser-Note: DBX flags {', '.join(dbx.flags_text(info.get('flags'))) or 'none'}\r\n")
            sink.add_bytes(nm, hdr.encode() + raw, rec.timestamp() if rec else None, name=nm)
            n_ok += 1
        for i, raw in enumerate(st["recovered"], 1):
            nm = _msg_name(i, _subject_of(raw[:65536].split(b"\r\n\r\n", 1)[0]))
            sink.add_bytes(f"[Recovered]/{nm}", b"X-Analyser-Source: Outlook Express DBX (recovered, not in index)"
                                                b"\r\n" + raw, name=nm)
        sink.item_meta.update({"mail_store": "Outlook Express DBX", "support_level": "full",
                               "mail_reconciliation": reconciliation(
                                   "DBX header item count", st["declared_count"], n_ok, st["errors"],
                                   {"recovered_items": len(st["recovered"]),
                                    "index_entries": len(st["messages"])})})
    finally:
        if fh is not None:
            buf.close()
            fh.close()


def _expand_store(src: Source, sink: ChildSink, fn):
    buf, fh = _buffer(src)
    try:
        def emit(member, data, mtime):
            sink.add_bytes(member, data, mtime)
        sink.item_meta.update(fn(buf, emit))
    finally:
        if fh is not None:
            buf.close()
            fh.close()


_FOXMAIL_SEP = re.compile(rb"\x10{7}\x11{6}(.?)\r?\n", re.S)


def expand_foxmail(src: Source, sink: ChildSink):
    """Foxmail .box mailbox: messages separated by 0x10*7 0x11*6 + status byte + newline."""
    from analyser.extract.mailformats.recon import reconciliation
    buf, fh = _buffer(src)
    try:
        seps = list(_FOXMAIL_SEP.finditer(buf))
        n = 0
        for i, m in enumerate(seps):
            end = seps[i + 1].start() if i + 1 < len(seps) else len(buf)
            raw = bytes(buf[m.end():end])
            if not raw.strip():
                continue
            n += 1
            nm = _msg_name(n, _subject_of(raw[:65536].split(b"\n\n", 1)[0].split(b"\r\n\r\n", 1)[0]))
            st = m.group(1).decode("latin-1")
            hdr = f"X-Analyser-Source: Foxmail .box message (status byte '{st}')\r\n".encode()
            sink.add_bytes(nm, hdr + raw, _email_date(raw[:65536]), name=nm)
        sink.item_meta.update({"mail_store": "Foxmail mailbox (.box)", "support_level": "full",
                               "mail_reconciliation": reconciliation("Foxmail separators", len(seps), n, 0)})
    finally:
        if fh is not None:
            buf.close()
            fh.close()


def expand_nsf(src: Source, sink: ChildSink):
    from analyser.extract.mailformats.stores import nsf_expand
    _expand_store(src, sink, nsf_expand)


def expand_oe4(src: Source, sink: ChildSink):
    from analyser.extract.mailformats.stores import oe4_expand
    _expand_store(src, sink, oe4_expand)


def expand_groupwise(src: Source, sink: ChildSink, outer_name: str):
    from analyser.extract.mailformats.stores import groupwise_expand
    _expand_store(src, sink, lambda b, e: groupwise_expand(b, e, os.path.basename(outer_name)))


def expand_edb(src: Source, sink: ChildSink):
    from analyser.extract.mailformats.stores import edb_expand

    def emit(member, data, mtime):
        sink.add_bytes(member, data, mtime)
    try:
        with src.open() as fo:
            sink.item_meta.update(edb_expand(fo, emit))
    except LimitReached:
        raise
    except Exception as e:  # damaged / dirty-shutdown database: strings fallback
        buf, fh = _buffer(src)
        try:
            from analyser.extract.mailformats.stores import text_runs
            sink.add_bytes("[EDB extracted text].txt", text_runs(buf).encode("utf-8"))
        finally:
            if fh is not None:
                buf.close()
                fh.close()
        sink.item_meta.update({"mail_store": "ESE database (EDB)", "support_level": "partial",
                               "extraction": "strings",
                               "support_note": f"libesedb could not open the database ({type(e).__name__}: "
                                               f"{str(e)[:150]}); readable text extracted"})


# ======================================================================
# Outlook for Mac .olm (zip of XML messages)
# ======================================================================
OLM_XML_MAX = 256 * 1024 * 1024


def expand_olm(src: Source, sink: ChildSink):
    from analyser.extract import mail as mailx
    with src.open() as f, zipfile.ZipFile(f) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        by_name = {i.filename: i for i in infos}
        used: set[str] = set()
        counters: dict[str, int] = {}
        n_msgs = 0
        n_xml = n_bad = 0
        for info in infos:
            fn = info.filename
            if "com.microsoft.__Messages/" not in fn or not fn.lower().endswith(".xml"):
                continue
            n_xml += 1
            if info.file_size > OLM_XML_MAX or info.flag_bits & 1:
                n_bad += 1  # kept as a raw member below
                continue
            try:
                xml = zf.read(info)
                msgs = mailx.olm_messages(xml)
            except LimitReached:
                raise
            except Exception:
                n_bad += 1  # kept as a raw member below (searchable XML)
                continue
            if not msgs:
                continue
            used.add(fn)
            folder = fn.split("com.microsoft.__Messages/", 1)[1].rsplit("/", 1)[0] if "/" in \
                fn.split("com.microsoft.__Messages/", 1)[1] else ""
            acct = fn.split("/com.microsoft.__Messages/", 1)[0]
            acct = acct.split("/")[-1] if acct else ""
            prefix = "/".join(x for x in (acct, folder) if x)
            for m in msgs:
                atts = []
                for a in m.get("attachments", []):
                    url = (a.get("url") or "").lstrip("/")
                    ai = by_name.get(url) or next((by_name[k] for k in (url, url.split("/", 1)[-1])
                                                   if k in by_name), None)
                    if ai is not None and ai.file_size <= 64 * 1024 * 1024 and not ai.flag_bits & 1:
                        try:
                            atts.append((a.get("name") or ai.filename.rsplit("/", 1)[-1], zf.read(ai),
                                         a.get("type") or "application/octet-stream", a.get("cid")))
                            used.add(ai.filename)
                        except Exception:
                            pass
                data = mailx.compose_eml(m["headers"], m.get("plain"), m.get("html"), atts)
                counters[prefix] = counters.get(prefix, 0) + 1
                nm = _msg_name(counters[prefix], m.get("subject") or "")
                sink.add_bytes(f"{prefix}/{nm}" if prefix else nm, data, m.get("time"), name=nm)
                n_msgs += 1
        sink.item_meta["olm_messages"] = n_msgs
        from analyser.extract.mailformats.recon import reconciliation
        sink.item_meta["mail_reconciliation"] = reconciliation(
            "OLM message XML files", n_xml, n_xml - n_bad, n_bad,
            {"messages": n_msgs, "note": "unparseable message XML files are kept as raw members" if n_bad else None})
        for info in infos:
            if info.filename in used:
                continue
            try:
                with zf.open(info) as mm:
                    sink.add_stream(info.filename, mm.read, _dt_to_epoch(info.date_time), info.compress_size,
                                    info.file_size)
            except LimitReached:
                raise
            except Exception as e:
                _drop_last_if(sink, info.filename)
                sink.add_placeholder(info.filename, "corrupt", f"{type(e).__name__}: {e}", size=info.file_size)


# ======================================================================
# Split archives (.001/.002..., .z01...) - parts after the first are not expanded again
# ======================================================================
_SPLIT_NUM = re.compile(r"^(.*)\.(\d{3})$")
_SPLIT_ZIP = re.compile(r"^(.*)\.z(\d{2})$", re.I)


def expand_split(src: Source, sink: ChildSink, outer_name: str):
    from .logical.split_tar import expand_split_tar   # name.tar.0/.1, name.tar.001/.002 joined natively
    if expand_split_tar(src, sink, outer_name):
        return
    base = os.path.basename(outer_name.replace("\\", "/"))
    m = _SPLIT_ZIP.match(base)
    if m:
        sink.item_meta["split_volume_of"] = m.group(1) + ".zip"
        return
    m = _SPLIT_NUM.match(base)
    if m and int(m.group(2)) > 1:
        sink.item_meta["split_volume_of"] = f"{m.group(1)}.{'1'.zfill(len(m.group(2)))}"
        sink.item_meta["split_part"] = int(m.group(2))
        return
    if src.path is None:
        sink.item_meta["split_first_part"] = True
    # first part: 7-Zip joins the sibling parts itself (.001 + .002 + ...)
    expand_7zcli(src, sink, outer_name, fmt="split archive")


# ======================================================================
# Outlook PST / OST
# ======================================================================
def expand_pst(src: Source, sink: ChildSink, outer_name: str = ""):
    from .pst import expand_pst as _pst
    _pst(src, sink, outer_name)


# ======================================================================
# Dispatch
# ======================================================================
CLI_KINDS = {"cab", "iso", "arj", "lzh", "wim", "dmg", "xar", "cpio", "ar", "rpm", "z"}


def _with_cli_fallback(fn, src: Source, sink: ChildSink, outer_name: str, label: str):
    """Run a Python expander; if it fails before producing anything, retry with 7-Zip."""
    snap = sink.snapshot()
    try:
        fn()
    except LimitReached:
        raise
    except Exception as e:
        if len(sink.children) > snap[0] or not _tool_7z(sink):
            raise  # keep partial results; the worker marks the container corrupt
        sink.rollback(snap)
        try:
            expand_7zcli(src, sink, outer_name, fmt=label)
        except LimitReached:
            raise
        except Exception:
            sink.rollback(snap)
            raise e
        sink.item_meta["python_error"] = f"{type(e).__name__}: {str(e)[:200]}"


def _mobile_after(kind: str, src: Source, sink: ChildSink, outer_name: str):
    """Phone file-system dumps in a ZIP / TAR: platform detection + UFD beside the ZIP (never raises)."""
    from .logical.mobile_detect import after_expand
    from .logical.vendor_dumps import after_detect, before_detect   # Magnet ACQUIRE, GrayKey, EIFT, ADB tars
    before_detect(kind, src, sink, outer_name)
    after_expand(kind, src, sink, outer_name)
    after_detect(kind, src, sink, outer_name)


def expand(kind: str, src: Source, sink: ChildSink, outer_name: str):
    """Dispatch on TypeInfo.container. Raises LimitReached handled by caller."""
    if kind == "zip":
        try:
            _with_cli_fallback(lambda: expand_zip(src, sink), src, sink, outer_name, "ZIP")
        finally:   # also after max_members: a phone file system is usually larger than the limit
            _mobile_after(kind, src, sink, outer_name)
    elif kind == "office":
        expand_office(src, sink, outer_name)
    elif kind == "7z":
        _with_cli_fallback(lambda: expand_7z(src, sink), src, sink, outer_name, "7z")
    elif kind == "rar":
        expand_rar(src, sink, outer_name)
    elif kind == "tar":
        try:
            _with_cli_fallback(lambda: expand_tar(src, sink), src, sink, outer_name, "TAR")
        finally:   # also after max_members: a phone file system is usually larger than the limit
            _mobile_after(kind, src, sink, outer_name)
    elif kind in ("gzip", "bzip2", "xz"):
        try:
            _with_cli_fallback(lambda: expand_compressed(src, sink, kind, outer_name), src, sink, outer_name,
                               kind)
        finally:
            if sink.item_meta.get("compressed_tar"):
                _mobile_after("tar", src, sink, outer_name)
    elif kind == "zstd":
        try:
            expand_zstd(src, sink, outer_name)
        finally:
            if sink.item_meta.get("compressed_tar"):
                _mobile_after("tar", src, sink, outer_name)
    elif kind == "mbox":
        expand_mbox(src, sink)
    elif kind == "eml":
        expand_eml(src, sink)
    elif kind == "msg":
        expand_msg(src, sink)
    elif kind == "pst":
        expand_pst(src, sink, outer_name)
    elif kind == "olm":
        _with_cli_fallback(lambda: expand_olm(src, sink), src, sink, outer_name, "OLM")
    elif kind == "tnef":
        expand_tnef(src, sink)
    elif kind == "p7m":
        expand_p7m(src, sink, outer_name)
    elif kind == "dbx":
        expand_dbx(src, sink)
    elif kind == "oe4":
        expand_oe4(src, sink)
    elif kind == "nsf":
        expand_nsf(src, sink)
    elif kind == "edb":
        expand_edb(src, sink)
    elif kind == "groupwise":
        expand_groupwise(src, sink, outer_name)
    elif kind == "foxmail":
        expand_foxmail(src, sink)
    elif kind == "split":
        expand_split(src, sink, outer_name)
    elif kind == "ufdr":   # Cellebrite UFDR package (analyser/ingest/logical/ufdr.py)
        from .logical.ufdr import expand_ufdr
        expand_ufdr(src, sink)
    elif kind == "ad1":    # AccessData AD1 logical image (analyser/ingest/logical/ad1.py)
        from .logical.ad1 import expand_ad1
        expand_ad1(src, sink, outer_name)
    elif kind == "ewf_logical":   # EnCase L01/Lx01 logical evidence (analyser/ingest/logical/ewf_logical.py)
        from .logical.ewf_logical import expand_ewf_logical
        expand_ewf_logical(src, sink, outer_name)
    # --- mobile extraction containers (analyser/ingest/logical/{clbx,ufd,itunes_backup,adb_backup}.py) ---
    elif kind == "clbx":
        from .logical.clbx import expand_clbx
        expand_clbx(src, sink)
    elif kind == "ufd":           # Cellebrite .ufd / .ufdx descriptor
        from .logical.ufd import expand_ufd
        expand_ufd(src, sink, outer_name)
    elif kind == "itunes_backup":  # ZIP of an iTunes / Finder backup folder
        from .logical.itunes_backup import expand_itunes_zip
        expand_itunes_zip(src, sink)
    elif kind == "itunes_manifest":  # Manifest.plist of a backup folder: catalogue + files read from beside it
        from .logical.itunes_backup import expand_itunes_folder
        expand_itunes_folder(src, sink, outer_name)
    elif kind == "oxygen_backup":  # Oxygen Forensic .ofb / .ofbx / .ofbr (analyser/ingest/logical/oxygen.py)
        from .logical.oxygen import expand_oxygen
        expand_oxygen(src, sink, outer_name)
    elif kind == "adb_backup":    # Android adb backup (.ab)
        from .logical.adb_backup import expand_adb_backup
        expand_adb_backup(src, sink)
    elif kind == "huawei_backup":  # ZIP of a Huawei HiSuite / KoBackup backup folder
        from .logical.huawei_backup import expand_huawei_zip
        expand_huawei_zip(src, sink)
    elif kind == "huawei_backup_info":  # info.xml of a Huawei backup folder: backup read from beside it
        from .logical.huawei_backup import expand_huawei_folder
        expand_huawei_folder(src, sink, outer_name)
    elif kind == "keychain":      # iOS keychain export (GrayKey keychain.plist, EIFT keychain.xml)
        from .logical.vendor_dumps import expand_keychain
        expand_keychain(src, sink, outer_name)
    elif kind == "vendor_guide":  # vendor format not readable natively: 'unsupported' + export guidance
        from .logical.vendor_guide import expand_vendor_guide
        expand_vendor_guide(src, sink, outer_name)
    elif kind in MEDIA_KINDS:   # media artifacts (analyser/extract/parsers/media_artifacts): derived child items
        from analyser.extract.parsers.media_artifacts import expand as expand_media
        expand_media(kind, src, sink, outer_name)
    elif kind in CLI_KINDS:
        expand_7zcli(src, sink, outer_name, fmt=_FMT_NAMES.get(kind, kind.upper()))
