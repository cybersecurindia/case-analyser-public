"""Cellebrite CLBX full-file-system extractions (``.clbx``: a ZIP) - container expander.

Layout (public specification github.com/cellebrite-labs/clbx, README "version 0.3.0"; read as a format reference)::

    filesystem{suffix}/          extracted file tree (stored, uncompressed)
    metadata{suffix}/metadata.msgpack     MessagePack map  path -> {mode uid gid size inode mtime ctime atime btime
                                          links prot xattr}  (times in nanoseconds; AUTHORITATIVE metadata)
    metadata{suffix}/filesystem.msgpack   {"mount_point": "/private/var"}  (missing -> "/")
    extra/                       vendor files (e.g. the .ufd descriptor, keychain / keystore records)
    version                      "CLBX-<semver>"

Detection is by content: a root ``version`` member starting with ``CLBX-`` and at least one
``metadata*/metadata.msgpack`` member (analyser/extract/sniff.py).

Children: every file of every ``filesystem{suffix}/`` tree under its ORIGINAL DEVICE PATH
(``mount_point`` + path, e.g. ``private/var/mobile/Library/SMS/sms.db``) with the times of its metadata record
(mtime, atime, birth time -> ctime column; the inode change time, uid/gid, mode, inode and iOS protection class go
to the child's meta). Folders are implied by the file paths (counted, not emitted: a phone has hundreds of thousands
and each explicit folder would use up ``max_members``). Everything
outside the file-system trees (``version``, ``metadata*/``, ``extra/``) is kept under its path inside the ZIP.
Records the metadata lists but whose content was not extracted (BFU / AFU partial extractions) are counted and
sampled in the container's meta (``clbx.metadata_only``); symbolic links are listed there too (not followed).

The container gets ``meta.clbx`` (version, file systems, counts) and ONE device record (``meta.mobile_device`` +
a ``device.info`` artifact): platform detection on the extracted tree (mobile_detect.detect) plus a ``.ufd`` found
under ``extra/`` (device, extraction type, tool version).

MessagePack is decoded by the small streaming reader below (no extra dependency).
"""
from __future__ import annotations

import stat
import struct
import zipfile

from ..containers import ChildSink, LimitReached, Source, _dt_to_epoch, expand_zip
from . import mobile_detect

_NO_TIME = (-(1 << 63), (1 << 63) - 1)
_REC = struct.Struct("<qqqqqqqqqq")   # mode size uid gid inode prot mtime atime btime ctime  (missing = INT64_MIN)
_REC_FIELDS = ("mode", "size", "uid", "gid", "inode", "prot", "mtime", "atime", "btime", "ctime")
_MISSING = -(1 << 63)
SAMPLE = 200


class MsgpackError(ValueError):
    pass


# ================================================================================================ MessagePack
class MsgpackReader:
    """Minimal streaming MessagePack decoder (spec: github.com/msgpack/msgpack/blob/master/spec.md).

    str -> str (bytes when not valid UTF-8), bin -> bytes, ext -> (type, bytes)."""

    def __init__(self, fh, bufsize: int = 1 << 20):
        self.fh = fh
        self.buf = b""
        self.pos = 0
        self.bufsize = bufsize

    def _take(self, n: int) -> bytes:
        if self.pos + n > len(self.buf):
            rest = self.buf[self.pos:]
            need = n - len(rest)
            more = self.fh.read(max(need, self.bufsize))
            if len(more) < need:
                raise MsgpackError("unexpected end of MessagePack data")
            self.buf = rest + more
            self.pos = 0
        b = self.buf[self.pos:self.pos + n]
        self.pos += n
        return b

    def _byte(self) -> int:
        if self.pos >= len(self.buf):
            self._take(1)
            self.pos -= 1
        v = self.buf[self.pos]
        self.pos += 1
        return v

    def map_header(self) -> int:
        b = self._byte()
        if 0x80 <= b <= 0x8F:
            return b & 0x0F
        if b == 0xDE:
            return struct.unpack(">H", self._take(2))[0]
        if b == 0xDF:
            return struct.unpack(">I", self._take(4))[0]
        raise MsgpackError(f"expected a map, found type byte 0x{b:02x}")

    @staticmethod
    def _str(raw: bytes):
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw

    def unpack(self, depth: int = 0):
        if depth > 64:
            raise MsgpackError("MessagePack nesting too deep")
        b = self._byte()
        if b <= 0x7F:
            return b
        if b >= 0xE0:
            return b - 0x100
        if 0xA0 <= b <= 0xBF:
            return self._str(self._take(b & 0x1F))
        if 0x80 <= b <= 0x8F:
            return self._map(b & 0x0F, depth)
        if 0x90 <= b <= 0x9F:
            return [self.unpack(depth + 1) for _ in range(b & 0x0F)]
        t = self._take
        if b == 0xC0:
            return None
        if b == 0xC2:
            return False
        if b == 0xC3:
            return True
        if b in (0xC4, 0xC5, 0xC6):
            n = struct.unpack({0xC4: ">B", 0xC5: ">H", 0xC6: ">I"}[b], t({0xC4: 1, 0xC5: 2, 0xC6: 4}[b]))[0]
            return t(n)
        if b in (0xC7, 0xC8, 0xC9):
            n = struct.unpack({0xC7: ">B", 0xC8: ">H", 0xC9: ">I"}[b], t({0xC7: 1, 0xC8: 2, 0xC9: 4}[b]))[0]
            typ = struct.unpack(">b", t(1))[0]
            return (typ, t(n))
        if b == 0xCA:
            return struct.unpack(">f", t(4))[0]
        if b == 0xCB:
            return struct.unpack(">d", t(8))[0]
        if 0xCC <= b <= 0xCF:
            fmt, n = {0xCC: (">B", 1), 0xCD: (">H", 2), 0xCE: (">I", 4), 0xCF: (">Q", 8)}[b]
            return struct.unpack(fmt, t(n))[0]
        if 0xD0 <= b <= 0xD3:
            fmt, n = {0xD0: (">b", 1), 0xD1: (">h", 2), 0xD2: (">i", 4), 0xD3: (">q", 8)}[b]
            return struct.unpack(fmt, t(n))[0]
        if 0xD4 <= b <= 0xD8:
            n = {0xD4: 1, 0xD5: 2, 0xD6: 4, 0xD7: 8, 0xD8: 16}[b]
            typ = struct.unpack(">b", t(1))[0]
            return (typ, t(n))
        if b in (0xD9, 0xDA, 0xDB):
            n = struct.unpack({0xD9: ">B", 0xDA: ">H", 0xDB: ">I"}[b], t({0xD9: 1, 0xDA: 2, 0xDB: 4}[b]))[0]
            return self._str(t(n))
        if b in (0xDC, 0xDD):
            n = struct.unpack(">H" if b == 0xDC else ">I", t(2 if b == 0xDC else 4))[0]
            return [self.unpack(depth + 1) for _ in range(n)]
        if b in (0xDE, 0xDF):
            n = struct.unpack(">H" if b == 0xDE else ">I", t(2 if b == 0xDE else 4))[0]
            return self._map(n, depth)
        raise MsgpackError(f"invalid MessagePack type byte 0x{b:02x}")

    def _map(self, n: int, depth: int) -> dict:
        out = {}
        for _ in range(n):
            k = self.unpack(depth + 1)
            v = self.unpack(depth + 1)
            try:
                out[k] = v
            except TypeError:       # unhashable key (list/dict) - keep as text
                out[repr(k)] = v
        return out


def msgpack_loads(data: bytes):
    import io
    return MsgpackReader(io.BytesIO(data)).unpack()


# ================================================================================================ helpers
def _ns(v) -> float | None:
    """CLBX stat time (nanoseconds) -> epoch seconds; None for a missing / extreme value."""
    if not isinstance(v, int) or isinstance(v, bool) or v in _NO_TIME or v == _MISSING:
        return None
    s = v / 1e9
    if not -62135596800 <= s <= 253402300799:
        return None
    return s


def _key(k) -> str | None:
    if isinstance(k, str):
        return k
    if isinstance(k, bytes):
        try:
            return k.decode("utf-8")
        except UnicodeDecodeError:
            return k.decode("latin-1")
    return None


def _pack(rec: dict) -> bytes:
    vals = []
    for f in _REC_FIELDS:
        v = rec.get(f)
        vals.append(v if isinstance(v, int) and not isinstance(v, bool) and _MISSING <= v < (1 << 63) else _MISSING)
    return _REC.pack(*vals)


def _unpack(b: bytes | None) -> dict:
    if not b:
        return {}
    return {f: (None if v == _MISSING else v) for f, v in zip(_REC_FIELDS, _REC.unpack(b))}


def read_metadata(zf: zipfile.ZipFile, member: str, summary: dict) -> dict[str, bytes]:
    """metadata.msgpack -> {path (no leading '/'): packed stat record}. Streams one record at a time."""
    out: dict[str, bytes] = {}
    with zf.open(member) as fh:
        rd = MsgpackReader(fh)
        n = rd.map_header()
        for _ in range(n):
            k = _key(rd.unpack())
            v = rd.unpack()
            if k is None or not isinstance(v, dict):
                continue
            if v.get("xattr"):
                summary["xattr_records"] = summary.get("xattr_records", 0) + 1
            out[k.lstrip("/")] = _pack(v)
    return out


def read_version(zf: zipfile.ZipFile) -> str | None:
    try:
        with zf.open("version") as r:
            v = r.read(200).decode("utf-8", "replace").strip()
    except KeyError:
        return None
    return v if v.startswith("CLBX-") else None


def is_clbx_names(names) -> bool:
    s = set(names)
    return "version" in s and any(n.startswith("metadata") and n.endswith("/metadata.msgpack") and n.count("/") == 1
                                  for n in names)


def filesystems(names) -> list[str]:
    """suffixes of the metadata{suffix}/metadata.msgpack members, in name order."""
    out = []
    for n in names:
        if n.startswith("metadata") and n.endswith("/metadata.msgpack") and n.count("/") == 1:
            out.append(n[len("metadata"):-len("/metadata.msgpack")])
    return sorted(out)


def _zdt(zi):
    import datetime as _dt
    try:
        return _dt.datetime(*zi.date_time)
    except (TypeError, ValueError):
        return None


def _join(mount: str, rel: str) -> str:
    mount = (mount or "/").replace("\\", "/").strip("/")
    rel = rel.strip("/")
    return f"{mount}/{rel}" if mount else rel


# ================================================================================================ expander
def expand_clbx(src: Source, sink: ChildSink):
    f = src.open()
    try:
        zf = zipfile.ZipFile(f)
    except zipfile.BadZipFile:
        f.close()
        raise
    with f, zf:
        names = zf.namelist()
        version = read_version(zf)
        sfx = filesystems(names)
        if not version or not sfx:   # not CLBX after all: plain ZIP
            sink.item_meta["clbx"] = {"version": version, "note": "no CLBX version/metadata members; expanded as ZIP"}
            expand_zip(Source(path=src.path, data=src.data), sink)
            mobile_detect.after_expand("zip", src, sink, "")
            return
        summary: dict = {"version": version, "filesystems": [], "members": 0, "files": 0, "folders": 0,
                         "with_metadata": 0, "without_metadata": 0, "symlinks": 0, "special_files": 0,
                         "metadata_only": 0, "other_members": 0}
        sink.item_meta["clbx"] = summary
        fs_info = []
        for s in sfx:
            mount = "/"
            try:
                with zf.open(f"metadata{s}/filesystem.msgpack") as r:
                    d = msgpack_loads(r.read(1 << 20))
                    if isinstance(d, dict) and isinstance(d.get("mount_point"), str):
                        mount = d["mount_point"] or "/"
            except KeyError:
                pass
            except Exception as e:  # noqa: BLE001
                summary.setdefault("errors", []).append(f"filesystem{s}: filesystem.msgpack: {type(e).__name__}: {e}")
            recs: dict[str, bytes] = {}
            try:
                recs = read_metadata(zf, f"metadata{s}/metadata.msgpack", summary)
            except Exception as e:  # noqa: BLE001 - still list every member, with ZIP times
                summary.setdefault("errors", []).append(
                    f"metadata{s}/metadata.msgpack: {type(e).__name__}: {str(e)[:200]}")
            fs_info.append({"suffix": s, "prefix": f"filesystem{s}/", "mount_point": mount, "recs": recs,
                            "seen": set()})
            summary["filesystems"].append({"suffix": s, "mount_point": mount, "metadata_records": len(recs)})
        # longest prefix first so 'filesystem1/' never shadows 'filesystem10/'
        by_prefix = sorted(fs_info, key=lambda x: -len(x["prefix"]))
        if sink.passwords:
            zf.setpassword(sink.passwords[0].encode("utf-8"))
        ufd_texts: list[tuple[str, bytes]] = []
        symlinks: list[dict] = []
        try:
            for zi in zf.infolist():
                fs = next((x for x in by_prefix if zi.filename.startswith(x["prefix"])), None)
                summary["members"] += 1
                ztime = _dt_to_epoch(_zdt(zi))
                if fs is None:
                    _other(zf, zi, sink, summary, ztime, ufd_texts)
                    continue
                rel = zi.filename[len(fs["prefix"]):].rstrip("/")
                if not rel:
                    continue
                fs["seen"].add(rel)
                rec = _unpack(fs["recs"].get(rel))
                dev = _join(fs["mount_point"], rel)
                mode = rec.get("mode")
                zmode = (zi.external_attr >> 16) & 0xFFFF
                kind_mode = mode if mode is not None else zmode
                mtime = _ns(rec.get("mtime"))
                meta = _child_meta(zi.filename, rec)
                if zi.is_dir() or (kind_mode and stat.S_ISDIR(kind_mode)):
                    # folders are implied by their files' paths; not emitted as explicit children so a phone's
                    # hundreds of thousands of folders do not use up max_members (their times stay in metadata)
                    summary["folders"] += 1
                    continue
                if kind_mode and stat.S_ISLNK(kind_mode):
                    summary["symlinks"] += 1
                    if len(symlinks) < SAMPLE:
                        try:
                            target = zf.read(zi)[:1024].decode("utf-8", "replace")
                        except Exception:  # noqa: BLE001
                            target = None
                        symlinks.append({"path": "/" + dev, "target": target})
                    continue
                if kind_mode and not stat.S_ISREG(kind_mode):
                    summary["special_files"] += 1   # device / socket / fifo: stored as empty files
                summary["files"] += 1
                summary["with_metadata" if rec else "without_metadata"] += 1
                if zi.flag_bits & 1 and not sink.passwords:
                    sink.add_placeholder(dev, "encrypted", "encrypted ZIP member (password required)",
                                         size=zi.file_size, mtime=mtime if mtime is not None else ztime)
                    continue
                n_before = len(sink.children)
                with zf.open(zi) as fh:
                    sink.add_stream(dev, fh.read, mtime=mtime if mtime is not None else ztime,
                                    comp_size=zi.compress_size, declared=zi.file_size)
                if len(sink.children) > n_before:
                    ch = sink.children[-1]
                    ch["ctime"] = _ns(rec.get("btime"))
                    ch["atime"] = _ns(rec.get("atime"))
                    ch["meta"] = meta
        except LimitReached:
            _finish(fs_info, summary, symlinks, sink, ufd_texts, zf)
            raise
        _finish(fs_info, summary, symlinks, sink, ufd_texts, zf)


def _other(zf, zi, sink, summary, ztime, ufd_texts):
    """version / metadata*/ / extra/ and anything else outside the file-system trees: kept under the ZIP path."""
    if zi.is_dir():
        return
    summary["other_members"] += 1
    n_before = len(sink.children)
    with zf.open(zi) as fh:
        sink.add_stream(zi.filename, fh.read, mtime=ztime, comp_size=zi.compress_size, declared=zi.file_size)
    if len(sink.children) > n_before:
        ch = sink.children[-1]
        ch["meta"] = {"clbx_zip_path": zi.filename, "clbx_part": zi.filename.split("/", 1)[0]}
        if zi.filename.lower().startswith("extra/") and zi.filename.lower().endswith(".ufd"):
            b = mobile_detect.child_bytes(ch, 1 << 20)
            if b:
                ufd_texts.append((zi.filename, b))


def _head(zf, name: str) -> bytes:
    with zf.open(name) as r:
        return r.read(mobile_detect.MAX_READ)


def _child_meta(zip_name: str, rec: dict) -> dict:
    m = {"clbx_zip_path": zip_name}
    if rec:
        if rec.get("mode") is not None:
            m["mode"] = oct(rec["mode"])
        for k in ("uid", "gid", "inode"):
            if rec.get(k) is not None:
                m[k] = rec[k]
        if rec.get("prot") is not None:
            m["ios_protection_class"] = rec["prot"]
        ct = _ns(rec.get("ctime"))
        if ct is not None:
            m["inode_change_time"] = mobile_detect.iso(ct)
        if rec.get("size") is not None:
            m["recorded_size"] = rec["size"]
    else:
        m["clbx_note"] = "no record in metadata.msgpack; times from the ZIP entry"
    return m


def _finish(fs_info, summary, symlinks, sink, ufd_texts, zf=None):
    only = []
    n_only = 0
    for fs in fs_info:
        for path, b in fs["recs"].items():
            if path in fs["seen"] or not path:
                continue
            rec = _unpack(b)
            if rec.get("mode") is not None and not stat.S_ISREG(rec["mode"]):
                continue
            n_only += 1
            if len(only) < SAMPLE:
                only.append({"path": "/" + _join(fs["mount_point"], path), "size": rec.get("size"),
                             "mtime": mobile_detect.iso(_ns(rec.get("mtime")))})
        fs["recs"] = {}
    summary["metadata_only"] = n_only
    if only:
        summary["metadata_only_sample"] = only
    if symlinks:
        summary["symlinks_sample"] = symlinks
    # ---- device record (marker files read from the ZIP directly when the expansion stopped at a limit)
    kids = sink.children
    if sink.status == "limit" and zf is not None:
        def rename(n, _fs=fs_info):
            fs = next((x for x in sorted(_fs, key=lambda x: -len(x["prefix"])) if n.startswith(x["prefix"])), None)
            return _join(fs["mount_point"], n[len(fs["prefix"]):]) if fs else n
        names = [i.filename for i in zf.infolist() if not i.is_dir()]
        kids = kids + mobile_detect.pseudo_children(names, lambda n: _head(zf, n), rename)
    info = mobile_detect.detect(kids) or {}
    ext: dict = {"tool": "Cellebrite (CLBX)", "container_version": summary.get("version"),
                 "extraction_type": "Full file system"}
    from .ufd import parse_ufd, ufd_summary
    if not ufd_texts and zf is not None:      # not reached before a limit
        for zi in zf.infolist():
            low = zi.filename.lower()
            if low.startswith("extra/") and low.endswith(".ufd") and zi.file_size <= 4 * 1024 * 1024:
                try:
                    ufd_texts.append((zi.filename, zf.read(zi)))
                except Exception:  # noqa: BLE001
                    pass
                break
    for name, raw in ufd_texts:
        try:
            u = parse_ufd(raw)
        except Exception:  # noqa: BLE001
            continue
        us = ufd_summary(u)
        summary["ufd"] = {"member": name, **us}
        for k, v in us.get("device", {}).items():
            info.setdefault(k, v)
        for k, v in us.get("extraction", {}).items():
            if v not in (None, "", []):
                ext[k] = v
        break
    if not info.get("platform"):
        names = " ".join(str(fs.get("mount_point")) for fs in fs_info)
        info["platform"] = "ios" if "private/var" in names else None
        if not info["platform"]:
            info.pop("platform")
    info.setdefault("extraction_source", "Cellebrite CLBX")
    mobile_detect.record(sink, info, "clbx", f"clbx:{info.get('platform') or 'unknown'}:device", extraction=ext)


__all__ = ["expand_clbx", "MsgpackReader", "msgpack_loads", "is_clbx_names", "read_version", "LimitReached"]
