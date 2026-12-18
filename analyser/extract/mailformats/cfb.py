"""Minimal Compound File Binary (MS-CFB v3, 512-byte sectors) writer.

Reading is done with ``olefile`` (BSD). Writing is needed to re-materialise OLE attachments of
Outlook items (an attachment stored as a sub-storage, PR_ATTACH_METHOD = 6) as standalone files,
and to build test fixtures. ``tree`` maps names to ``bytes`` (stream) or ``dict`` (storage).
"""
from __future__ import annotations

import struct

SECTOR = 512
MINI = 64
MINI_CUTOFF = 4096
FREESECT, ENDOFCHAIN, FATSECT, DIFSECT, NOSTREAM = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD, 0xFFFFFFFC, 0xFFFFFFFF


def _key(name: str):
    return (len(name), name.upper())


class _Entry:
    __slots__ = ("name", "typ", "data", "children", "left", "right", "child", "start", "size", "sid", "clsid")

    def __init__(self, name, typ, data=b"", clsid=b""):
        self.name, self.typ, self.data = name, typ, data
        self.children: list = []
        self.left = self.right = self.child = NOSTREAM
        self.start, self.size, self.sid = ENDOFCHAIN, 0, 0
        self.clsid = clsid


def _balance(entries: list) -> int:
    """Link sorted siblings as a balanced binary tree (all black); returns the root sid."""
    if not entries:
        return NOSTREAM
    mid = len(entries) // 2
    root = entries[mid]
    root.left = _balance(entries[:mid])
    root.right = _balance(entries[mid + 1:])
    return root.sid


def write_cfb(tree: dict, root_clsid: bytes = b"") -> bytes:
    entries: list[_Entry] = []
    root = _Entry("Root Entry", 5, clsid=root_clsid)
    entries.append(root)

    def add(node: _Entry, sub: dict):
        kids = []
        for name, val in sub.items():
            if isinstance(val, dict):
                e = _Entry(name[:31], 1, clsid=val.get("\x00clsid", b"") if isinstance(val.get("\x00clsid"), bytes)
                           else b"")
            else:
                e = _Entry(name[:31], 2, bytes(val))
            e.sid = len(entries)
            entries.append(e)
            kids.append((e, val))
        for e, val in kids:
            if isinstance(val, dict):
                add(e, {k: v for k, v in val.items() if k != "\x00clsid"})
        node.children = sorted((e for e, _ in kids), key=lambda x: _key(x.name))
        node.child = _balance(node.children)

    add(root, tree)

    # mini stream
    mini = bytearray()
    minifat: list[int] = []
    big: list[_Entry] = []
    for e in entries:
        if e.typ != 2:
            continue
        e.size = len(e.data)
        if e.size == 0:
            e.start = ENDOFCHAIN
        elif e.size < MINI_CUTOFF:
            n = (e.size + MINI - 1) // MINI
            e.start = len(minifat)
            minifat.extend(range(e.start + 1, e.start + n))
            minifat.append(ENDOFCHAIN)
            mini += e.data + b"\x00" * (n * MINI - e.size)
        else:
            big.append(e)

    sectors: list[bytes] = []
    fat: list[int] = []

    def alloc(data: bytes) -> int:
        if not data:
            return ENDOFCHAIN
        n = (len(data) + SECTOR - 1) // SECTOR
        start = len(sectors)
        for i in range(n):
            sectors.append(data[i * SECTOR:(i + 1) * SECTOR].ljust(SECTOR, b"\x00"))
            fat.append(start + i + 1 if i < n - 1 else ENDOFCHAIN)
        return start

    root.start = alloc(bytes(mini)) if mini else ENDOFCHAIN
    root.size = len(mini)
    for e in big:
        e.start = alloc(e.data)
    minifat_start = alloc(b"".join(struct.pack("<I", x) for x in minifat)) if minifat else ENDOFCHAIN
    n_minifat = (len(minifat) * 4 + SECTOR - 1) // SECTOR

    def dirent(e: _Entry) -> bytes:
        nm = e.name.encode("utf-16-le") + b"\x00\x00"
        return (nm.ljust(64, b"\x00") + struct.pack("<HBB", len(nm), e.typ, 1) +
                struct.pack("<III", e.left, e.right, e.child) + (e.clsid or b"").ljust(16, b"\x00")[:16] +
                b"\x00" * 4 + b"\x00" * 16 + struct.pack("<IIi", e.start, e.size & 0xFFFFFFFF, 0))
    d = b"".join(dirent(e) for e in entries)
    d += b"\x00" * ((-len(d)) % SECTOR)
    # unused dir slots must be empty entries with NOSTREAM links
    empty = b"\x00" * 64 + struct.pack("<HBB", 0, 0, 0) + struct.pack("<III", NOSTREAM, NOSTREAM, NOSTREAM) + \
        b"\x00" * 36 + struct.pack("<IIi", 0, 0, 0)
    used = len(entries)
    d = d[:used * 128] + empty * ((len(d) // 128) - used)
    dir_start = alloc(d)

    # FAT + DIFAT sectors
    n_data = len(sectors)
    n_fat = n_dif = 0
    while True:
        total = n_data + n_fat + n_dif
        need_fat = (total + 127) // 128
        need_dif = 0 if need_fat <= 109 else (need_fat - 109 + 126) // 127
        if need_fat == n_fat and need_dif == n_dif:
            break
        n_fat, n_dif = need_fat, need_dif
    fat_start = n_data
    fat_secs = list(range(fat_start, fat_start + n_fat))
    fat.extend([FATSECT] * n_fat)
    dif_start = fat_start + n_fat
    fat.extend([DIFSECT] * n_dif)
    fat.extend([FREESECT] * (n_fat * 128 - len(fat)))
    fat_bytes = b"".join(struct.pack("<I", x) for x in fat)
    difat_head = fat_secs[:109] + [FREESECT] * (109 - min(109, len(fat_secs)))
    dif_bytes = b""
    rest = fat_secs[109:]
    for i in range(n_dif):
        chunk = rest[i * 127:(i + 1) * 127]
        chunk = chunk + [FREESECT] * (127 - len(chunk))
        nxt = dif_start + i + 1 if i < n_dif - 1 else ENDOFCHAIN
        dif_bytes += b"".join(struct.pack("<I", x) for x in chunk) + struct.pack("<I", nxt)
    hdr = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 16 +
           struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\x00" * 6 +
           struct.pack("<IIIIIIIII", 0, n_fat, dir_start, 0, MINI_CUTOFF, minifat_start, n_minifat,
                       dif_start if n_dif else ENDOFCHAIN, n_dif))
    hdr += b"".join(struct.pack("<I", x) for x in difat_head)
    assert len(hdr) == 512
    return hdr + b"".join(sectors) + fat_bytes + dif_bytes


def storage_to_tree(ole, path: list[str]) -> dict:
    """Read a sub-storage of an olefile.OleFileIO into a ``write_cfb`` tree (for OLE attachments)."""
    out: dict = {}
    plen = len(path)
    for entry in ole.listdir(streams=True, storages=True):
        if entry[:plen] != path or len(entry) == plen:
            continue
        rel = entry[plen:]
        node = out
        for part in rel[:-1]:
            node = node.setdefault(part, {})
        if ole.get_type(entry) == 2:
            node[rel[-1]] = ole.openstream(entry).read()
        else:
            node.setdefault(rel[-1], {})
    return out
