"""Split TAR sequences reassembled natively: ``name.tar.0, name.tar.1, ...`` and ``name.tar.001, name.tar.002, ...``
(also compressed: ``name.tar.gz.001``).

Phone acquisition tools split large file-system tars (FAT32 targets, upload limits). Each part is still added as its
own item (hashed on its own, so the chain of custody covers every part); the FIRST part expands the whole sequence
by reading the parts one after the other as one stream. Later parts record ``split_volume_of`` (the first part).

Rules: the parts are the files beside the first part with the same stem and a numeric suffix; the sequence starts at
the lowest number present (0 or 1) and must be consecutive. A gap stops the stream there: what was read is kept,
the container is marked corrupt ("part N missing") and later parts are listed as not used. Only used when the first
part starts with a TAR header (or a gzip / bzip2 / xz stream with ``.tar`` in the name); anything else falls back to
the generic split handling (7-Zip).
"""
from __future__ import annotations

import os
import re
import tarfile

_TAR_SPLIT = re.compile(r"^(.*\.(?:tar|tar\.gz|tgz|tar\.xz|txz|tar\.bz2|tbz2?))\.(\d{1,4})$", re.I)
_COMP_MAGIC = (b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00")


def tar_split_name(name: str) -> tuple[str, int, str] | None:
    """(stem, index, digits) for a split-tar part name, else None."""
    base = os.path.basename((name or "").replace("\\", "/"))
    m = _TAR_SPLIT.match(base)
    if not m:
        return None
    return m.group(1), int(m.group(2)), m.group(2)


def is_tar_split_name(name: str) -> bool:
    return tar_split_name(name) is not None


def _is_stream_start(head: bytes) -> bool:
    return (len(head) >= 262 and head[257:262] == b"ustar") or head.startswith(_COMP_MAGIC)


def sequence(path: str) -> tuple[list[tuple[int, str]], list[int], list[str]]:
    """(consecutive parts [(index, path)] from the lowest index, missing indices, unused later parts)."""
    info = tar_split_name(path)
    if info is None:
        return [], [], []
    stem, _, _ = info
    d = os.path.dirname(os.path.abspath(path))
    found: dict[int, str] = {}
    for n in os.listdir(d):
        t = tar_split_name(n)
        if t and t[0] == stem:
            found.setdefault(t[1], os.path.join(d, n))
    if not found:
        return [], [], []
    idx = sorted(found)
    first = idx[0]
    parts, missing, unused = [], [], []
    i = first
    while i in found:
        parts.append((i, found[i]))
        i += 1
    if i <= idx[-1]:
        missing = [j for j in range(i, idx[-1] + 1) if j not in found]
        unused = [found[j] for j in idx if j > i]
    return parts, missing, unused


class _Concat:
    """Read-only stream over several files in order."""

    def __init__(self, paths: list[str]):
        self.paths = list(paths)
        self.cur = None
        self.i = -1
        self.consumed = 0

    def _next(self) -> bool:
        if self.cur is not None:
            self.cur.close()
        self.i += 1
        if self.i >= len(self.paths):
            self.cur = None
            return False
        self.cur = open(self.paths[self.i], "rb")
        return True

    def read(self, n: int = -1) -> bytes:
        n = 1 << 20 if n is None or n < 0 else n
        out = bytearray()
        while len(out) < n:
            if self.cur is None and not self._next():
                break
            b = self.cur.read(n - len(out))
            if not b:
                if not self._next():
                    break
                continue
            out += b
        self.consumed += len(out)
        return bytes(out)

    def close(self):
        if self.cur is not None:
            self.cur.close()
            self.cur = None


def expand_split_tar(src, sink, outer_name: str) -> bool:
    """Handle a split-tar part. True when handled (first part expanded, or a later part recorded)."""
    info = tar_split_name(outer_name)
    if info is None:
        return False
    stem, idx, digits = info
    path = getattr(src, "path", None)
    with src.open() as f:
        head = f.read(4096)
    if path is None:
        # inside another container: the siblings are not reachable from here
        if idx > 1 or not _is_stream_start(head):
            sink.item_meta["split_volume_of"] = f"{stem}.(first part)"
            sink.item_meta["split_part"] = idx
            return True
        return False
    parts, missing, unused = sequence(path)
    if not parts:
        return False
    first_idx, first_path = parts[0]
    if os.path.abspath(first_path) != os.path.abspath(path):
        sink.item_meta["split_volume_of"] = os.path.basename(first_path)
        sink.item_meta["split_part"] = idx
        return True
    if not _is_stream_start(head):
        return False
    from ..containers import _tar_members
    sizes = []
    for _, p in parts:
        try:
            sizes.append(os.path.getsize(p))
        except OSError:
            sizes.append(None)
    total = sum(s or 0 for s in sizes)
    sink.item_meta["split_tar"] = {"parts": [os.path.basename(p) for _, p in parts], "sizes": sizes,
                                   "first_index": first_idx, "missing_parts": missing,
                                   "unused_parts": [os.path.basename(p) for p in unused]}
    stream = _Concat([p for _, p in parts])
    try:
        with tarfile.open(fileobj=stream, mode="r|*") as tf:
            _tar_members(tf, sink, total)
    except tarfile.ReadError as e:
        if not sink.children:
            raise
        sink.set_status("corrupt", f"split TAR stream ended early: {e}")
    except EOFError as e:
        sink.set_status("corrupt", f"split TAR truncated: {e}")
    finally:
        stream.close()
    if missing:
        sink.set_status("corrupt", f"split TAR: part {stem}.{missing[0]} missing - members after it were not read")
    try:
        from .mobile_detect import after_expand
        from .vendor_dumps import after_detect, before_detect
        before_detect("tar", None, sink, stem)
        after_expand("tar", None, sink, stem)
        after_detect("tar", None, sink, stem)
    except Exception:  # noqa: BLE001
        pass
    return True


__all__ = ["expand_split_tar", "is_tar_split_name", "tar_split_name", "sequence"]
