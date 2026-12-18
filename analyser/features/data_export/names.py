"""Windows-safe export paths for the data export (analyser/features/data_export).

* every path segment is made valid on Windows (NTFS / exFAT) and on Linux / macOS file systems: characters
  illegal on Windows (``<>:"/\\|?*`` and control characters) become ``_``, trailing dots / spaces are removed,
  reserved device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9, also with an extension such as ``CON.txt``) get a
  leading ``_``; a segment longer than 255 UTF-16 code units or 255 UTF-8 bytes is shortened and gets a
  ``~<8 hex>`` suffix derived from the full original name (deterministic, unique in practice), keeping the
  extension.
* ``PathAllocator`` gives every exported file a unique relative path. Names are compared case-insensitively
  (Windows / macOS), so ``a.txt`` and ``A.TXT`` in one folder become ``a.txt`` and ``A (2).TXT``; a file and a
  folder of the same name are kept apart the same way. Suffixes depend only on the order of allocation (the
  planner allocates in item id order), so the same case and request always give the same paths.
* optional total-length cap (``max_path``): the folder part of a too long path is replaced by its first segments
  plus ``~<12 hex>`` (hash of the original folder path) so the path fits; the manifest keeps the original path.

Long paths on Windows are written through the ``\\\\?\\`` prefix (``long_path()``), so no cap is needed for the
export itself; the cap exists for media / tools that cannot open paths over 260 characters.
"""
from __future__ import annotations

import hashlib
import os
import re

ILLEGAL = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", *(f"COM{i}" for i in range(1, 10)),
            *(f"LPT{i}" for i in range(1, 10)), "COM\u00b9", "COM\u00b2", "COM\u00b3", "LPT\u00b9", "LPT\u00b2",
            "LPT\u00b3"}
SEG_LIMIT = 255
#: folder / file names written by the export itself at the export root (kept free of planned files)
ROOT_RESERVED = ("manifest.csv", "manifest.xlsx", "manifest.json", "export_log.txt", "export_summary.pdf",
                 "export_info.json", ".dx_state.sqlite", ".dx_state.sqlite-journal", ".dx_staging")


def _digest(s: str, n: int = 8) -> str:
    return hashlib.sha1(s.encode("utf-8", "surrogatepass")).hexdigest()[:n]


def _fits(s: str, limit: int) -> bool:
    if len(s) > limit:        # quick path: UTF-16 units >= code points
        return False
    b = s.encode("utf-8", "surrogatepass")
    if len(b) > limit:
        return False
    return len(s.encode("utf-16-le", "surrogatepass")) // 2 <= limit


def split_ext(name: str) -> tuple[str, str]:
    """('report', '.pdf'); a leading dot is not an extension; extensions longer than 16 characters are not
    treated as one."""
    i = name.rfind(".")
    if i <= 0 or len(name) - i > 17:
        return name, ""
    return name[:i], name[i:]


def safe_segment(name: str | None, limit: int = SEG_LIMIT, fallback: str = "_") -> str:
    s = ILLEGAL.sub("_", "" if name is None else str(name))
    s = s.rstrip(" .")
    if not s or s in (".", ".."):
        s = fallback
    if s.split(".")[0].rstrip(" ").upper() in RESERVED:
        s = "_" + s
    if not _fits(s, limit):
        root, ext = split_ext(s)
        tag = "~" + _digest(str(name))
        keep = root
        while keep and not _fits(keep + tag + ext, limit):
            keep = keep[:-max(1, len(keep) // 8 if len(keep) > 64 else 1)]
        s = (keep.rstrip(" .") or "_") + tag + ext
        if not _fits(s, limit):            # absurdly long extension
            s = s[:limit // 4] + tag
    return s


def suffixed(name: str, n: int, is_dir: bool = False) -> str:
    if is_dir:
        return f"{name} ({n})"
    root, ext = split_ext(name)
    return f"{root} ({n}){ext}"


def _key(path_cf: str) -> bytes:
    return hashlib.blake2b(path_cf.encode("utf-8", "surrogatepass"), digest_size=12).digest()


class PathAllocator:
    """Unique, case-insensitive relative paths ('/' separated). Memory: one 12-byte digest per allocated path and
    one dict entry per distinct folder."""

    def __init__(self, max_path: int = 0, reserved_root: tuple[str, ...] = ROOT_RESERVED):
        self.max_path = int(max_path or 0)
        self.taken: set[bytes] = set()
        self.dirs: dict[bytes, str] = {}      # key(original folder path, case-folded) -> allocated folder path
        for r in reserved_root:
            self.taken.add(_key(r.casefold()))

    def _dir(self, segs: list[str]) -> str:
        """Allocated folder path for already-sanitised segments."""
        alloc = ""
        orig = ""
        for s in segs:
            orig = f"{orig}/{s}" if orig else s
            k = _key("d:" + orig.casefold())
            got = self.dirs.get(k)
            if got is None:
                cand, n = s, 2
                while _key(f"{alloc}/{cand}".casefold() if alloc else cand.casefold()) in self.taken:
                    cand = suffixed(s, n, True)
                    n += 1
                got = f"{alloc}/{cand}" if alloc else cand
                self.taken.add(_key(got.casefold()))
                self.dirs[k] = got
            alloc = got
        return alloc

    def _cap(self, segs: list[str]) -> list[str]:
        if not self.max_path or len("/".join(segs)) <= self.max_path or len(segs) < 2:
            return segs
        name = segs[-1]
        folder = segs[:-1]
        tag = "~" + _digest("/".join(folder), 12)
        head: list[str] = []
        for s in folder[:2]:
            if len("/".join(head + [s, tag, name])) <= self.max_path:
                head.append(s)
        out = head + [tag]
        room = self.max_path - len("/".join(out)) - 1
        if len(name) > room > 8:
            root, ext = split_ext(name)
            name = root[:max(1, room - len(ext) - 9)] + "~" + _digest(segs[-1]) + ext
        return out + [name]

    def file(self, segs: list[str]) -> str:
        """Allocate a file path; ``segs`` are raw names (sanitised here)."""
        segs = [safe_segment(s) for s in segs]
        segs = self._cap(segs)
        parent = self._dir(segs[:-1])
        base = segs[-1]
        cand, n = base, 2
        while True:
            p = f"{parent}/{cand}" if parent else cand
            k = _key(p.casefold())
            if k not in self.taken:
                self.taken.add(k)
                return p
            cand = suffixed(base, n)
            n += 1

    def folder(self, segs: list[str]) -> str:
        segs = [safe_segment(s) for s in segs]
        if self.max_path and len("/".join(segs)) > self.max_path:
            segs = self._cap(segs + ["_"])[:-1]
        return self._dir(segs)


def long_path(path: str) -> str:
    """Absolute path usable beyond MAX_PATH on Windows (``\\\\?\\`` prefix); unchanged elsewhere."""
    if os.name != "nt":
        return path
    p = os.path.abspath(path)
    if p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


def join(root: str, rel: str) -> str:
    return long_path(os.path.join(root, *rel.split("/")))
