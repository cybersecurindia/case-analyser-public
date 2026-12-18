"""EnCase logical evidence files (L01 / Lx01) — read-only expander using libewf's file-entry API (pyewf).

libewf (libewf-python, LGPL-3, already a dependency of the disk-image engine) parses the "ltree" section of a logical
evidence file and exposes the file entries (`handle.get_root_file_entry()`, `file_entry.sub_file_entries`, names,
sizes, creation/modification/access/entry-modification times, stored MD5/SHA-1, `read()`).

The flags that libewf does not expose (folder vs. empty file, deleted, hidden/system, deletion time) are read from the
ltree text of EWF1 L01 files by a small parser (format: libewf documentation "Expert Witness Compression Format",
chapter "Ltree section", GFDL) and matched to libewf's entries by their position in the tree; when the two do not
agree, only libewf's values are used.

Logical vs. physical: L01 segments start with "LVF\\x09\\x0d\\x0a\\xff\\x00", Lx01 with "LEF2\\r\\n\\x81\\x00"; an E01/Ex01
(EVF) whose volume section records media type 0x0e (logical evidence) is treated the same way (see is_logical_ewf()).
"""
from __future__ import annotations

import hashlib
import os
import re
import struct

L01_MAGIC = b"LVF\x09\x0d\x0a\xff\x00"
LX01_MAGIC = b"LEF2\r\n\x81\x00"
E01_MAGIC = b"EVF\x09\x0d\x0a\xff\x00"
_DESC = struct.Struct("<16sQQ40sI")

FLAG_NAMES = {0x2: "hidden", 0x4: "system", 0x8: "archive", 0x10: "link", 0x80: "deleted", 0x1000: "hard_link",
              0x2000: "stream", 0x100000: "internal", 0x02000000: "folder", 0x04000000: "sparse"}


class EWFLogicalError(Exception):
    pass


# ----------------------------------------------------------------------------------------------- detection
def _first_sections(head: bytes):
    off = 13
    for _ in range(32):
        if off + _DESC.size > len(head):
            return
        typ, nxt, size, _pad, _ck = _DESC.unpack_from(head, off)
        t = typ.rstrip(b"\0").decode("ascii", "replace")
        yield t, off + _DESC.size
        if t in ("next", "done") or nxt <= off:
            return
        off = nxt


def head_kind(head: bytes) -> str | None:
    """'l01' (LVF), 'lx01' (LEF2), 'e01_logical' (EVF with media type 0x0e) or None."""
    if head.startswith(L01_MAGIC):
        return "l01"
    if head.startswith(LX01_MAGIC):
        return "lx01"
    if head.startswith(E01_MAGIC):
        for t, body in _first_sections(head):
            if t in ("volume", "disk", "data"):
                if body < len(head) and head[body] == 0x0E:
                    return "e01_logical"
                return None
    return None


def segment_number(head: bytes) -> int:
    if head.startswith((L01_MAGIC, E01_MAGIC)) and len(head) >= 11:
        return struct.unpack_from("<H", head, 9)[0]
    if head.startswith(LX01_MAGIC) and len(head) >= 16:
        return struct.unpack_from("<I", head, 12)[0]
    return 1


_SEG_EXT = re.compile(r"\.([LlEe])(x?)(\d\d|[A-Za-z]{2})$")


def _segment_files(path: str) -> list[str]:
    try:
        import pyewf
        segs = pyewf.glob(path)
        if segs:
            return list(segs)
    except Exception:  # noqa: BLE001 - name not in EWF naming scheme: open the single file
        pass
    return [path]


# ----------------------------------------------------------------------------------------------- ltree (flags)
def read_ltree(segments: list[str]) -> str | None:
    """UTF-16 ltree text of an EWF1 L01 (last segment holding one), or None."""
    for seg in reversed(segments):
        try:
            with open(seg, "rb") as f:
                if not f.read(8).startswith((L01_MAGIC, E01_MAGIC)):
                    return None
                f.seek(0, os.SEEK_END)
                fsize = f.tell()
                off = 13
                for _ in range(100000):
                    if off + _DESC.size > fsize:
                        break
                    f.seek(off)
                    typ, nxt, size, _pad, _ck = _DESC.unpack(f.read(_DESC.size))
                    t = typ.rstrip(b"\0").decode("ascii", "replace")
                    if t == "ltree":
                        f.seek(off + _DESC.size)
                        hdr = f.read(48)
                        n = struct.unpack_from("<Q", hdr, 16)[0]
                        if n <= 0 or n > 512 * 1024 * 1024:
                            return None
                        return f.read(n).decode("utf-16-le", "replace")
                    if t in ("next", "done") or nxt <= off:
                        break
                    off = nxt
        except OSError:
            continue
    return None


def ltree_entries(text: str) -> list[dict] | None:
    """File entries of the ltree 'entry' category in pre-order (root excluded): dicts of the type indicators."""
    lines = text.split("\n")
    try:
        i = lines.index("entry")
    except ValueError:
        return None
    types = lines[i + 2].rstrip("\r").split("\t")
    pos = i + 3
    out: list[dict] = []

    def entry(depth: int):
        nonlocal pos
        if depth > 256 or pos + 1 >= len(lines):
            raise ValueError("ltree truncated")
        cnt = lines[pos].rstrip("\r").split("\t")
        n_sub = int(cnt[1]) if len(cnt) > 1 and cnt[1].strip() else 0
        vals = lines[pos + 1].rstrip("\r").split("\t")
        pos += 2
        out.append(dict(zip(types, vals)))
        for _ in range(n_sub):
            entry(depth + 1)

    try:
        entry(0)
    except (ValueError, IndexError):
        return None
    return out[1:]


def _flags(d: dict | None) -> tuple[int, list[str]]:
    if not d:
        return 0, []
    try:
        v = int(d.get("opr") or "0", 0)
    except ValueError:
        try:
            v = int(d.get("opr") or "0", 16)
        except ValueError:
            v = 0
    return v, [n for b, n in FLAG_NAMES.items() if v & b]


# ----------------------------------------------------------------------------------------------- expander
def _ts(fn):
    try:
        v = fn()
    except Exception:  # noqa: BLE001 - value not set
        return None
    return float(v) if v else None


def _hash(fn):
    try:
        v = fn()
    except Exception:  # noqa: BLE001 - not stored
        return None
    v = (v or "").strip().lower()
    return v if v and set(v) != {"0"} else None


def _acquisition(h) -> dict:
    out: dict = {}
    try:
        out.update({k: v for k, v in (h.get_header_values() or {}).items() if v})
    except Exception:  # noqa: BLE001
        pass
    try:
        hv = h.get_hash_values() or {}
        for k, v in hv.items():
            if v:
                out[f"stored_{k.lower().replace('-', '')}"] = v.lower()
    except Exception:  # noqa: BLE001
        pass
    return out


def expand_ewf_logical(src, sink, outer_name: str = ""):
    """Container expander for kind 'ewf_logical' (see analyser/ingest/containers.py)."""
    from ..containers import _ensure_path, _rm

    fh = src.open()
    try:
        head = fh.read(65536)
    finally:
        if src.path is not None:
            fh.close()
    kind = head_kind(head) or "l01"
    sink.item_meta["logical_image"] = {"l01": "L01", "lx01": "Lx01", "e01_logical": "E01 (logical)"}.get(kind, "L01")
    num = segment_number(head)
    if num > 1:
        base = os.path.basename((outer_name or "").replace("\\", "/"))
        sink.item_meta["l01_segment_of"] = re.sub(r"\.([A-Za-z]x?)[0-9A-Za-z]{2}$",
                                                  lambda m: f".{m.group(1)}01", base) or "the first segment"
        sink.item_meta["l01_segment"] = num
        return
    try:
        import pyewf
    except ImportError:
        sink.set_status("unsupported", "L01/Lx01 needs libewf-python (pyewf), which is not installed")
        return
    path, is_tmp = _ensure_path(src, sink, ".L01" if kind != "lx01" else ".Lx01")
    h = pyewf.handle()
    try:
        segs = _segment_files(path) if not is_tmp else [path]
        try:
            h.open(segs)
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if "encrypt" in msg.lower():
                sink.set_status("encrypted", f"Encrypted logical evidence file — not opened ({msg[:200]})")
                return
            raise EWFLogicalError(f"libewf could not open the logical evidence file: {msg[:300]}")
        im = sink.item_meta
        im["l01_segments"] = len(segs)
        acq = _acquisition(h)
        if acq:
            im["acquisition"] = acq
        try:
            root = h.get_root_file_entry()
        except Exception as e:  # noqa: BLE001
            raise EWFLogicalError(f"no file entries (ltree) could be read: {str(e)[:300]}")
        if root is None:
            raise EWFLogicalError("no file entries (ltree) in this file")
        extras = None
        if kind != "lx01":
            txt = read_ltree(segs)
            extras = ltree_entries(txt) if txt else None
        _walk(root, sink, extras, im)
    finally:
        try:
            h.close()
        except Exception:  # noqa: BLE001
            pass
        if is_tmp:
            _rm(path)


def _walk(root, sink, extras, im):
    from ..containers import LimitReached

    counts = {"files": 0, "folders": 0, "match": 0, "mismatch": 0, "not_stored": 0, "unreadable": 0, "deleted": 0}
    idx = [0]
    stack = [(root, "", 0)]
    first = True
    # libewf tree in pre-order; extras (ltree rows) are in the same order
    try:
        while stack:
            e, parent, depth = stack.pop()
            if first:
                first = False
                kids = [e.get_sub_file_entry(i) for i in range(e.number_of_sub_file_entries)]
                for k in reversed(kids):
                    stack.append((k, "", 1))
                continue
            x = extras[idx[0]] if extras is not None and idx[0] < len(extras) else None
            idx[0] += 1
            try:
                name = e.name or "NoName"
            except Exception:  # noqa: BLE001
                name = "NoName"
            if x is not None and (x.get("n") or "NoName") != name:
                extras, x = None, None      # ltree rows do not line up with libewf's entries: ignore them
                im["l01_ltree_note"] = "ltree flags could not be matched to the entries; not used"
            member = f"{parent}/{name}" if parent else name
            nsub = e.number_of_sub_file_entries
            flags_v, flags = _flags(x)
            is_dir = nsub > 0 or bool(flags_v & 0x02000000) or (x is not None and x.get("p") == "1")
            times = {"created": _ts(e.get_creation_time_as_integer), "modified": _ts(e.get_modification_time_as_integer),
                     "accessed": _ts(e.get_access_time_as_integer),
                     "entry_modified": _ts(e.get_entry_modification_time_as_integer)}
            meta = {"logical_image": im.get("logical_image", "L01"), "l01_path": member}
            if flags:
                meta["l01_attributes"] = [f for f in flags if f != "folder"]
                if not meta["l01_attributes"]:
                    meta.pop("l01_attributes")
            if "deleted" in flags:
                meta["deleted"] = True
                counts["deleted"] += 1
            if x is not None and (x.get("dl") or "").strip() not in ("", "0"):
                try:
                    meta["l01_deleted_time"] = float(int(x["dl"]))
                except ValueError:
                    pass
            if times["entry_modified"] is not None:
                meta["l01_entry_modified"] = times["entry_modified"]
            if is_dir:
                counts["folders"] += 1
                sink.check_room()
                sink.children.append({"member": member, "name": name, "is_dir": True, "size": None,
                                      "mtime": times["modified"], "ctime": times["created"],
                                      "atime": times["accessed"], "data": None, "tmp": None, "status": None,
                                      "detail": None, "meta": meta})
                kids = [e.get_sub_file_entry(i) for i in range(nsub)]
                for k in reversed(kids):
                    stack.append((k, member, depth + 1))
                continue
            counts["files"] += 1
            size = e.size or 0
            md5, sha1 = hashlib.md5(), hashlib.sha1()

            def read(n, _e=e, _md5=md5, _sha1=sha1):
                b = _e.read(n)
                if b:
                    _md5.update(b)
                    _sha1.update(b)
                return b

            n_before = len(sink.children)
            try:
                sink.add_stream(member, read, mtime=times["modified"], declared=size, name=name)
            except LimitReached:
                raise
            except Exception as ex:  # noqa: BLE001 - one unreadable entry must not lose the others
                counts["unreadable"] += 1
                sink.add_placeholder(member, "corrupt", f"L01 file entry data unreadable: {str(ex)[:300]}",
                                     size=size, mtime=times["modified"], name=name)
            ch = sink.children[-1] if len(sink.children) > n_before else None
            if ch is None:
                continue
            ch["ctime"], ch["atime"] = times["created"], times["accessed"]
            if ch.get("status") is None:
                stored = {k: v for k, v in (("md5", _hash(lambda: e.md5_hash_value)),
                                            ("sha1", _hash(lambda: e.sha1_hash_value))) if v}
                got = {"md5": md5.hexdigest(), "sha1": sha1.hexdigest()}
                bad = [f"{k.upper().replace('SHA1', 'SHA-1')} stored {v}, computed {got[k]}"
                       for k, v in stored.items() if got[k] != v]
                check = "not_stored" if not stored else ("mismatch" if bad else "match")
                counts[check] += 1
                meta["l01_hash_check"] = check
                if stored:
                    meta["l01_stored_hashes"] = stored
                if bad:
                    ch["content_status"] = "corrupt"
                    ch["content_detail"] = "Stored hash mismatch: " + "; ".join(bad)
            ch["meta"] = meta
    finally:
        counts = {k: v for k, v in counts.items() if v}
        im["l01_items"] = counts
        if counts.get("mismatch"):
            im["l01_hash_mismatches"] = counts["mismatch"]
        if extras is not None and idx[0] != len(extras):
            im.setdefault("l01_ltree_note", "ltree flags could not be matched to all entries")
