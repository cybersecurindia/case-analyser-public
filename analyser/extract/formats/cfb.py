"""Minimal Compound File Binary (OLE2, [MS-CFB] v3) writer.

Used to re-materialise an embedded OLE storage (e.g. a Word document embedded in a Word/Excel/PowerPoint file's
ObjectPool / MBD storage) as a standalone file so it can be indexed and opened as its own child item, and by the
tests to build synthetic legacy-Office fixtures. Supports nested storages, mini stream, files up to ~7 MiB of FAT
(109 FAT sectors, no DIFAT)."""
from __future__ import annotations

import struct

SECT = 512
MINI = 64
CUTOFF = 4096
FREE, EOC, FATSECT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD
NOSTREAM = 0xFFFFFFFF


class _Node:
    def __init__(self, name: str, kind: int, data: bytes = b""):
        self.name, self.kind, self.data = name, kind, data
        self.children: dict[str, "_Node"] = {}
        self.sid = 0
        self.left = self.right = self.child = NOSTREAM
        self.start, self.size = EOC, 0


def _key(n: "_Node"):
    return (len(n.name), n.name.upper())


def write(entries: dict[str, bytes], root_clsid: bytes = b"\x00" * 16) -> bytes:
    """entries: {'WordDocument': b'...', 'ObjectPool/_123/CONTENTS': b'...'} -> CFB bytes."""
    root = _Node("Root Entry", 5)
    for path, data in entries.items():
        parts = [p for p in path.split("/") if p]
        cur = root
        for p in parts[:-1]:
            cur = cur.children.setdefault(p, _Node(p, 1))
        cur.children[parts[-1]] = _Node(parts[-1], 2, bytes(data))
    nodes: list[_Node] = []

    def number(n: _Node):
        n.sid = len(nodes)
        nodes.append(n)
        for c in n.children.values():
            number(c)
    number(root)

    def tree(items: list[_Node]) -> int:
        if not items:
            return NOSTREAM
        mid = len(items) // 2
        m = items[mid]
        m.left = tree(items[:mid])
        m.right = tree(items[mid + 1:])
        return m.sid
    for n in nodes:
        if n.kind in (1, 5):
            n.child = tree(sorted(n.children.values(), key=_key))

    # mini stream
    mini = bytearray()
    minifat: list[int] = []
    for n in nodes:
        if n.kind == 2 and len(n.data) < CUTOFF:
            n.size = len(n.data)
            if not n.data:
                n.start = EOC
                continue
            cnt = (len(n.data) + MINI - 1) // MINI
            n.start = len(minifat)
            minifat.extend(range(n.start + 1, n.start + cnt))
            minifat.append(EOC)
            mini += n.data + b"\x00" * (cnt * MINI - len(n.data))
    big = [n for n in nodes if n.kind == 2 and len(n.data) >= CUTOFF]

    def nsec(b: int) -> int:
        return (b + SECT - 1) // SECT
    dir_secs = nsec(len(nodes) * 128)
    minifat_secs = nsec(len(minifat) * 4)
    mini_secs = nsec(len(mini))
    data_secs = sum(nsec(len(n.data)) for n in big)
    fat_secs = 1
    while True:
        total = fat_secs + dir_secs + minifat_secs + mini_secs + data_secs
        need = (total + 127) // 128
        if need <= fat_secs:
            break
        fat_secs = need
    if fat_secs > 109:
        raise ValueError("compound file too large for the minimal writer")
    fat = [FREE] * (fat_secs * 128)
    pos = 0
    for i in range(fat_secs):
        fat[pos] = FATSECT
        pos += 1

    def chain(count: int) -> int:
        nonlocal pos
        if count == 0:
            return EOC
        start = pos
        for k in range(count):
            fat[pos] = pos + 1 if k < count - 1 else EOC
            pos += 1
        return start
    dir_start = chain(dir_secs)
    minifat_start = chain(minifat_secs)
    mini_start = chain(mini_secs)
    root.start, root.size = (mini_start if mini else EOC), len(mini)
    body = bytearray()
    for n in big:
        n.start = chain(nsec(len(n.data)))
        n.size = len(n.data)

    def ent(n: _Node) -> bytes:
        nm = n.name.encode("utf-16-le")[:62]
        return (nm + b"\x00" * (64 - len(nm)) + struct.pack("<HBB", len(nm) + 2, n.kind, 1) +
                struct.pack("<III", n.left, n.right, n.child) + (root_clsid if n.kind == 5 else b"\x00" * 16) +
                struct.pack("<IQQIII", 0, 0, 0, n.start, n.size & 0xFFFFFFFF, n.size >> 32))
    dirb = b"".join(ent(n) for n in nodes)
    dirb += (b"\x00" * 64 + struct.pack("<HBB", 0, 0, 0) + struct.pack("<III", NOSTREAM, NOSTREAM, NOSTREAM) +
             b"\x00" * 16 + struct.pack("<IQQIII", 0, 0, 0, 0, 0, 0)) * ((dir_secs * SECT - len(dirb)) // 128)
    mfb = b"".join(struct.pack("<I", x) for x in minifat)
    mfb += b"\xff" * (minifat_secs * SECT - len(mfb))
    hdr = bytearray(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 16 +
                    struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\x00" * 6 +
                    struct.pack("<IIIIIIIII", 0, fat_secs, dir_start, 0, CUTOFF, minifat_start if minifat else EOC,
                                minifat_secs, EOC, 0))
    difat = list(range(fat_secs)) + [FREE] * (109 - fat_secs)
    hdr += b"".join(struct.pack("<I", x) for x in difat)
    out = bytearray(hdr)
    out += b"".join(struct.pack("<I", x) for x in fat)
    out += dirb
    out += mfb
    out += bytes(mini) + b"\x00" * (mini_secs * SECT - len(mini))
    for n in big:
        out += n.data + b"\x00" * (nsec(len(n.data)) * SECT - len(n.data))
    return bytes(out)


def storage_to_bytes(ole, prefix: list[str]) -> bytes:
    """Copy every stream below an OLE storage path into a new standalone compound file."""
    entries = {}
    for p in ole.listdir(streams=True, storages=False):
        if p[:len(prefix)] == prefix and len(p) > len(prefix):
            entries["/".join(p[len(prefix):])] = ole.openstream(p).read()
    clsid = b"\x00" * 16
    try:
        cl = ole.getclsid(prefix)
        if cl:
            import uuid
            clsid = uuid.UUID(cl).bytes_le
    except Exception:  # noqa: BLE001
        pass
    return write(entries, clsid)
