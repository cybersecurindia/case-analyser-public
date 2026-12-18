"""Hand-built synthetic APFS container for tests (no Apple tools on Linux; nothing real or personal inside).

Structures follow Apple's "Apple File System Reference" (object headers with Fletcher-64, NX superblock,
checkpoint descriptor ring + checkpoint maps, ephemeral space manager with a chunk-info block and bitmap,
container and volume object maps, a two-level virtual file-system B-tree, a snapshot-metadata tree).

History encoded (transaction ids):
  xid 1  a stale file-system leaf node (oid 1031) holding inode 30 'ancient.txt' sits in FREE space
  xid 3  tree T3: /Documents/secret.txt (v1), /old_deleted.doc, /photo.jpg, /link -> Documents/secret.txt,
         /static/keep.txt ; snapshot 'snap-before' taken here ; checkpoint 3
  xid 4  T4 = T3 - old_deleted.doc + /Documents/tmp_deleted.txt ; checkpoint 4
  xid 5  T5 (current) = T4 - tmp_deleted.txt + /new.txt, secret.txt rewritten (v2) ; checkpoint 5
The leaf holding /static (oid 1032) is never rewritten, so every tree shares the same physical node.
"""
from __future__ import annotations

import struct

BS = 4096
NBLOCKS = 512
T0 = 1_767_225_600 * 10 ** 9   # 2026-01-01 UTC, ns

OT_NX, OT_BTREE, OT_BTREE_NODE, OT_SPACEMAN, OT_CIB, OT_OMAP, OT_CPMAP, OT_FS, OT_FSTREE, OT_SNAPMETA = (
    0x1, 0x2, 0x3, 0x5, 0x7, 0xB, 0xC, 0xD, 0xE, 0x10)
PHYS, EPH = 0x40000000, 0x80000000

CONTENT = {
    "secret_v1": b"Synthetic secret document, version one.\n" * 3,
    "secret_v2": b"Synthetic secret document, VERSION TWO (current).\n" * 2,
    "old_deleted": b"%DOC deleted before transaction 4\n" + bytes(range(256)) * 20,
    "photo": b"\xff\xd8\xff\xe0" + bytes((i * 31) % 256 for i in range(9000)) + b"\xff\xd9",
    "tmp_deleted": b"temporary file that lived only in transaction 4\n",
    "new": b"new file created in transaction 5\n",
    "keep": b"static file shared by every tree\n",
    "ancient": b"ancient text recovered from a stale node\n",
}


def fletcher64(b: bytes) -> int:
    n = (len(b) - 8) // 4
    w = struct.unpack_from(f"<{n}I", b, 8)
    m = 0xFFFFFFFF
    s1 = sum(w) % m
    s2 = sum(x * (n - i) for i, x in enumerate(w)) % m
    c1 = m - ((s1 + s2) % m)
    c2 = m - ((s1 + c1) % m)
    return (c2 << 32) | c1


def finish(b: bytearray, oid: int, xid: int, otype: int, subtype: int = 0) -> bytes:
    struct.pack_into("<QQII", b, 8, oid, xid, otype, subtype)
    struct.pack_into("<Q", b, 0, fletcher64(bytes(b)))
    return bytes(b)


def node(entries, *, oid, xid, otype, subtype, level=0, root=True, fixed=None, node_count=1, key_count=None):
    b = bytearray(BS)
    flags = (1 if root else 0) | (2 if level == 0 else 0) | (4 if fixed else 0)
    n = len(entries)
    toc_len = n * (4 if fixed else 8)
    struct.pack_into("<HHIHH", b, 32, flags, level, n, 0, toc_len)
    kstart = 56 + toc_len
    vend = BS - (40 if root else 0)
    ko = 0
    vo = 0
    for i, (k, v) in enumerate(entries):
        b[kstart + ko:kstart + ko + len(k)] = k
        vo += len(v)
        b[vend - vo:vend - vo + len(v)] = v
        if fixed:
            struct.pack_into("<HH", b, 56 + i * 4, ko, vo)
        else:
            struct.pack_into("<HHHH", b, 56 + i * 8, ko, len(k), vo, len(v))
        ko += len(k)
    assert kstart + ko < vend - vo, "node overflow"
    if root:
        ks, vs = fixed or (0, 0)
        struct.pack_into("<IIIIIIQQ", b, BS - 40, 0, BS, ks, vs, max((len(k) for k, _ in entries), default=0),
                         max((len(v) for _, v in entries), default=0), key_count if key_count is not None else n,
                         node_count)
    return finish(b, oid, xid, otype, subtype)


def jk(oid, typ):
    return struct.pack("<Q", (typ << 60) | oid)


def xf(fields):
    hdr = struct.pack("<HH", len(fields), 0)
    meta, data = b"", b""
    for t, fl, d in fields:
        meta += struct.pack("<BBH", t, fl, len(d))
        data += d + bytes((-len(d)) % 8)
    return hdr[:2] + struct.pack("<H", len(data)) + meta + data


def inode(oid, parent, mode, name, size=None, nlink=1, t=0, bsd=0):
    ts = T0 + t * 10 ** 9
    v = struct.pack("<QQQQQQQiIIIIIHHQ", parent, oid, ts, ts, ts, ts, 0, nlink, 0, 0, bsd, 501, 20, mode, 0, 0)
    fields = [(4, 2, name.encode() + b"\0")]
    if size is not None:
        alloc = -(-size // BS) * BS
        fields.append((8, 0x20, struct.pack("<QQQQQ", size, alloc, 0, size, 0)))
    return jk(oid, 3), v + xf(fields)


def drec(parent, name, fid, dtype, t=0):
    k = jk(parent, 9) + struct.pack("<H", len(name) + 1) + name.encode() + b"\0"
    return k, struct.pack("<QQH", fid, T0 + t * 10 ** 9, dtype)


def extent(oid, phys, size, logical=0):
    return jk(oid, 8) + struct.pack("<Q", logical), struct.pack("<QQQ", -(-size // BS) * BS, phys, 0)


def xattr_embedded(oid, name, data):
    k = jk(oid, 4) + struct.pack("<H", len(name) + 1) + name.encode() + b"\0"
    return k, struct.pack("<HH", 2, len(data)) + data


def _sortkey(kv):
    k = kv[0]
    v = struct.unpack_from("<Q", k, 0)[0]
    return (v & 0x0FFFFFFFFFFFFFFF, v >> 60, k[8:])


class Builder:
    def __init__(self):
        self.img = bytearray(BS * NBLOCKS)
        self.next = 16          # blocks 0..15: superblock, descriptor ring (1..8), data ring (9..12)
        self.used: set[int] = set(range(0, 13))

    def alloc(self, data: bytes, keep: bool = True) -> int:
        a = self.next
        self.next += 1
        self.img[a * BS:a * BS + len(data)] = data
        if keep:
            self.used.add(a)
        return a

    def put(self, addr, data):
        self.img[addr * BS:addr * BS + len(data)] = data


def build() -> tuple[bytes, dict]:
    B = Builder()
    D = {}
    # file data blocks
    D["secret_v1"] = B.alloc(CONTENT["secret_v1"])            # still referenced by the snapshot
    D["old_deleted"] = [B.alloc(CONTENT["old_deleted"][i:i + BS]) for i in range(0, len(CONTENT["old_deleted"]), BS)]
    D["photo"] = [B.alloc(CONTENT["photo"][i:i + BS]) for i in range(0, len(CONTENT["photo"]), BS)]
    D["keep"] = B.alloc(CONTENT["keep"])
    D["tmp_deleted"] = B.alloc(CONTENT["tmp_deleted"], keep=False)   # freed in xid 5
    D["secret_v2"] = B.alloc(CONTENT["secret_v2"])
    D["new"] = B.alloc(CONTENT["new"])
    D["ancient"] = B.alloc(CONTENT["ancient"], keep=False)
    assert len(D["old_deleted"]) == 2 and len(D["photo"]) == 3

    S_DIR, S_REG, S_LNK = 0o040755, 0o100644, 0o120755
    DT_DIR, DT_REG, DT_LNK = 4, 8, 10

    # leaf C (oid 1032): /static and its file - identical in every transaction
    leaf_c_recs = sorted([inode(40, 2, S_DIR, "static", nlink=1), drec(40, "keep.txt", 41, DT_REG),
                          inode(41, 40, S_REG, "keep.txt", len(CONTENT["keep"])),
                          extent(41, D["keep"], len(CONTENT["keep"]))], key=_sortkey)
    leaf_c = B.alloc(node(leaf_c_recs, oid=1032, xid=3, otype=OT_BTREE_NODE, subtype=OT_FSTREE, root=False))

    def tree(xid, files):
        """files: dict id -> (parent, name, kind, content key or link target). Returns (root addr, leaf addrs)."""
        recs = [inode(2, 1, S_DIR, "root", nlink=1), inode(16, 2, S_DIR, "Documents")]
        recs.append(drec(2, "Documents", 16, DT_DIR))
        recs.append(drec(2, "static", 40, DT_DIR))
        for fid, (parent, name, kind, ref) in files.items():
            if kind == "file":
                data_blocks = D[ref] if isinstance(D[ref], list) else [D[ref]]
                size = len(CONTENT[ref])
                recs.append(inode(fid, parent, S_REG, name, size, t=xid))
                for i, blk in enumerate(data_blocks):
                    recs.append(extent(fid, blk, min(BS, size - i * BS), logical=i * BS))
                recs.append(drec(parent, name, fid, DT_REG, t=xid))
            else:
                recs.append(inode(fid, parent, S_LNK, name, None, t=xid))
                recs.append(xattr_embedded(fid, "com.apple.fs.symlink", ref.encode() + b"\0"))
                recs.append(drec(parent, name, fid, DT_LNK, t=xid))
        recs.sort(key=_sortkey)
        a_recs = [r for r in recs if _sortkey(r)[0] < 19]
        b_recs = [r for r in recs if 19 <= _sortkey(r)[0] < 40]
        la = B.alloc(node(a_recs, oid=1030, xid=xid, otype=OT_BTREE_NODE, subtype=OT_FSTREE, root=False),
                     keep=xid in (3, 5))
        lb = B.alloc(node(b_recs, oid=1031, xid=xid, otype=OT_BTREE_NODE, subtype=OT_FSTREE, root=False),
                     keep=xid in (3, 5))
        root_entries = [(a_recs[0][0], struct.pack("<Q", 1030)), (b_recs[0][0], struct.pack("<Q", 1031)),
                        (leaf_c_recs[0][0], struct.pack("<Q", 1032))]
        root = B.alloc(node(root_entries, oid=1028, xid=xid, otype=OT_BTREE, subtype=OT_FSTREE, level=1,
                            node_count=4, key_count=len(recs) + len(leaf_c_recs)), keep=xid in (3, 5))
        return root, la, lb

    t3_files = {17: (16, "secret.txt", "file", "secret_v1"), 18: (2, "old_deleted.doc", "file", "old_deleted"),
                19: (2, "photo.jpg", "file", "photo"), 20: (2, "link", "link", "Documents/secret.txt")}
    t4_files = {k: v for k, v in t3_files.items() if k != 18}
    t4_files[21] = (16, "tmp_deleted.txt", "file", "tmp_deleted")
    t5_files = {k: v for k, v in t4_files.items() if k != 21}
    t5_files[17] = (16, "secret.txt", "file", "secret_v2")
    t5_files[22] = (2, "new.txt", "file", "new")
    trees = {x: tree(x, f) for x, f in ((3, t3_files), (4, t4_files), (5, t5_files))}

    # stale xid-1 leaf in free space (oid 1031: it once held inode 30)
    anc = sorted([inode(30, 2, S_REG, "ancient.txt", len(CONTENT["ancient"]), t=1),
                  extent(30, D["ancient"], len(CONTENT["ancient"]))], key=_sortkey)
    D["stale_node"] = B.alloc(node(anc, oid=1031, xid=1, otype=OT_BTREE_NODE, subtype=OT_FSTREE, root=False),
                              keep=False)

    # volume object maps (one omap version per checkpoint; the current one keeps the snapshot's mappings)
    def omap(entries, xid, keep):
        recs = sorted((struct.pack("<QQ", o, x), struct.pack("<IIQ", 0, BS, p)) for o, x, p in entries)
        tree_addr = B.alloc(node(recs, oid=B.next, xid=xid, otype=OT_BTREE | PHYS, subtype=OT_OMAP,
                                 fixed=(16, 16)), keep=keep)
        # patch the oid of a physical object = its own address (B.next was read before alloc incremented)
        om = bytearray(BS)
        struct.pack_into("<IIIIQQ", om, 32, 0, 0, OT_BTREE | PHYS, OT_BTREE | PHYS, tree_addr, 0)
        a = B.next
        return B.alloc(finish(om, a, xid, OT_OMAP | PHYS), keep=keep)

    def vmap(x):
        r, la, lb = trees[x]
        return [(1028, x, r), (1030, x, la), (1031, x, lb), (1032, 3, leaf_c)]

    # snapshot metadata tree + the snapshot's volume superblock copy
    def apsb(xid, omap_addr, snap_meta, nsnap, files, dirs):
        b = bytearray(BS)
        b[32:36] = b"APSB"
        struct.pack_into("<IQQQ", b, 36, 0, 0, 0, 0)          # case-sensitive (non-hashed dir records)
        struct.pack_into("<IIIQQQQQQQQQQQQ", b, 116, OT_BTREE, PHYS | OT_BTREE, PHYS | OT_BTREE, omap_addr, 1028, 0,
                         snap_meta, 0, 0, 100, files, dirs, 1, 0, nsnap)
        b[240:256] = bytes(range(16))
        struct.pack_into("<Q", b, 264, 1)                      # APFS_FS_UNENCRYPTED
        b[272:272 + 12] = b"apfs_synth 1"
        b[704:704 + 9] = b"Synthetic"
        struct.pack_into("<H", b, 964, 0x40)                   # role: Data
        return b

    om3 = omap(vmap(3), 3, keep=False)
    snap_sb = B.alloc(finish(apsb(3, om3, 0, 0, 5, 3), 1026, 3, OT_FS))
    sname = b"snap-before\0"
    smeta_val = struct.pack("<QQQQQIIH", 0, snap_sb, T0 + 3 * 10 ** 9, T0 + 3 * 10 ** 9, 0, 0, 0, len(sname)) + sname
    snap_tree = B.alloc(node([(jk(3, 1), smeta_val)], oid=B.next, xid=4, otype=OT_BTREE | PHYS,
                             subtype=OT_SNAPMETA))
    om4 = omap(vmap(4), 4, keep=False)
    om5 = omap(set(vmap(5) + vmap(3)), 5, keep=True)   # snapshot keeps the xid-3 mappings alive
    vsb = {3: B.alloc(finish(apsb(3, om3, 0, 0, 5, 3), 1026, 3, OT_FS), keep=False),
           4: B.alloc(finish(apsb(4, om4, snap_tree, 1, 5, 3), 1026, 4, OT_FS), keep=False),
           5: B.alloc(finish(apsb(5, om5, snap_tree, 1, 6, 3), 1026, 5, OT_FS))}
    com = {x: omap([(1026, x, vsb[x])], x, keep=(x == 5)) for x in (3, 4, 5)}

    # space manager (current): one chunk, one chunk-info block, one bitmap block
    cib_addr = B.next
    bm_addr = cib_addr + 1
    B.used.update({cib_addr, bm_addr})
    bitmap = bytearray(BS)
    for a in B.used:
        bitmap[a >> 3] |= 1 << (a & 7)
    free = NBLOCKS - len(B.used)
    cib = bytearray(BS)
    struct.pack_into("<II", cib, 32, 0, 1)
    struct.pack_into("<QQIIQ", cib, 40, 5, 0, NBLOCKS, free, bm_addr)
    B.alloc(finish(cib, cib_addr, 5, OT_CIB | PHYS))
    B.alloc(bytes(bitmap))

    def spaceman(xid):
        sm = bytearray(BS)
        struct.pack_into("<IIII", sm, 32, BS, BS * 8, 1, 1)
        struct.pack_into("<QQIIQI", sm, 48, NBLOCKS, 1, 1, 0, free, 0x400)
        struct.pack_into("<Q", sm, 0x400, cib_addr)
        return finish(sm, 1024, xid, OT_SPACEMAN | EPH)

    def nxsb(xid, omap_addr, desc_index):
        b = bytearray(BS)
        b[32:36] = b"NXSB"
        struct.pack_into("<IQ", b, 36, BS, NBLOCKS)
        b[72:88] = bytes(range(100, 116))
        struct.pack_into("<QQ", b, 88, 2000, xid + 1)
        struct.pack_into("<IIQQIIIIIIQQQII", b, 104, 8, 4, 1, 9, 0, 0, desc_index, 2, xid - 3, 1, 1024, omap_addr,
                         0, 0, 100)
        struct.pack_into("<Q", b, 184, 1026)
        return finish(b, 1, xid, OT_NX | EPH)

    def cpmap(xid):
        b = bytearray(BS)
        struct.pack_into("<II", b, 32, 1, 1)
        struct.pack_into("<IIIIQQQ", b, 40, OT_SPACEMAN | EPH, 0, BS, 0, 0, 1024, 9 + (xid - 3))
        return finish(b, 0, xid, OT_CPMAP | PHYS)

    for x in (3, 4, 5):
        slot = (x - 3) * 2
        B.put(1 + slot, cpmap(x))
        B.put(2 + slot, nxsb(x, com[x], slot))
        B.put(9 + (x - 3), spaceman(x))
    B.put(0, nxsb(5, com[5], 4))
    assert B.next < NBLOCKS
    info = {"data_blocks": D, "used": sorted(B.used), "free_blocks": free, "leaf_c": leaf_c, "trees": trees}
    return bytes(B.img), info
