"""Pure-Python, read-only APFS structure reader (Apple "Apple File System Reference", 2020-06-22).

Used by :mod:`.apfs` for what libfsapfs does not expose: **snapshots** (each snapshot's file-system tree),
**recovery of older / deleted objects** (older checkpoints' trees, stale B-tree nodes in free space),
**unallocated space** (space-manager bitmaps) and, when libfsapfs is unavailable, the live tree of
unencrypted volumes.

Objects: every metadata block starts with ``obj_phys`` (Fletcher-64 checksum, oid, xid, type, subtype).
Physical objects are addressed by block number; *virtual* objects through an object map (``omap``: B-tree of
(oid, xid) -> physical address); *ephemeral* objects (space manager) through the checkpoint map of the
checkpoint they belong to. A volume's file-system tree is a B-tree of j_* records keyed by
(object id << 0 | record type << 60, ...).

Software-encrypted volumes (FileVault on non-T2 Macs) encrypt the file-system tree: this reader then reports
the volume as unreadable and the caller falls back to libfsapfs (which can decrypt with a password).
"""
from __future__ import annotations

import struct
import zlib
from collections import OrderedDict
from typing import Callable, Iterator

NX_MAGIC = b"NXSB"
APSB_MAGIC = b"APSB"

# object types (o_type & 0xffff) and flags
OT_NX_SUPERBLOCK = 0x1
OT_BTREE = 0x2
OT_BTREE_NODE = 0x3
OT_SPACEMAN = 0x5
OT_SPACEMAN_CAB = 0x6
OT_SPACEMAN_CIB = 0x7
OT_SPACEMAN_BITMAP = 0x8
OT_OMAP = 0xB
OT_CHECKPOINT_MAP = 0xC
OT_FS = 0xD
OT_FSTREE = 0xE
OT_SNAPMETATREE = 0x10
OBJ_TYPE_MASK = 0xFFFF
OBJ_EPHEMERAL = 0x80000000
OBJ_PHYSICAL = 0x40000000
OBJ_ENCRYPTED = 0x10000000

# B-tree node flags
BTNODE_ROOT, BTNODE_LEAF, BTNODE_FIXED_KV_SIZE, BTNODE_HASHED, BTNODE_NOHEADER = 1, 2, 4, 8, 0x10
BTREE_INFO_SIZE = 40

# j record types
APFS_TYPE_SNAP_METADATA = 1
APFS_TYPE_EXTENT = 2
APFS_TYPE_INODE = 3
APFS_TYPE_XATTR = 4
APFS_TYPE_SIBLING_LINK = 5
APFS_TYPE_DSTREAM_ID = 6
APFS_TYPE_CRYPTO_STATE = 7
APFS_TYPE_FILE_EXTENT = 8
APFS_TYPE_DIR_REC = 9
APFS_TYPE_DIR_STATS = 10
APFS_TYPE_SNAP_NAME = 11
APFS_TYPE_SIBLING_MAP = 12
OBJ_ID_MASK = 0x0FFFFFFFFFFFFFFF

ROOT_DIR_PARENT = 1
ROOT_DIR_INO_NUM = 2
PRIV_DIR_INO_NUM = 3

# inode extended fields
INO_EXT_TYPE_NAME = 4
INO_EXT_TYPE_DSTREAM = 8
XATTR_DATA_STREAM = 1
XATTR_DATA_EMBEDDED = 2

# volume flags
APFS_FS_UNENCRYPTED = 0x1
APFS_INCOMPAT_CASE_INSENSITIVE = 0x1
APFS_INCOMPAT_NORMALIZATION_INSENSITIVE = 0x8
APFS_INCOMPAT_SEALED_VOLUME = 0x20
VOLUME_ROLES = {0: "none", 1: "System", 2: "User", 4: "Recovery", 8: "VM", 0x10: "Preboot", 0x20: "Installer",
                0x40: "Data", 0x80: "Baseband", 0xC0: "Update", 0x100: "xART", 0x140: "Hardware",
                0x180: "Backup", 0x1C0: "Sidecar", 0x200: "Enterprise", 0x240: "Prelogin", 0x280: "Reserved"}

S_IFMT, S_IFDIR, S_IFREG, S_IFLNK = 0o170000, 0o040000, 0o100000, 0o120000
UF_COMPRESSED = 0x20


class ApfsError(Exception):
    pass


def fletcher64(block: bytes) -> int:
    """APFS object checksum over block[8:] (stored in block[0:8])."""
    n = (len(block) - 8) // 4
    words = struct.unpack_from(f"<{n}I", block, 8)
    m = 0xFFFFFFFF
    s1 = sum(words) % m
    s2 = sum(w * (n - i) for i, w in enumerate(words)) % m
    c1 = m - ((s1 + s2) % m)
    c2 = m - ((s1 + c1) % m)
    return (c2 << 32) | c1


def checksum_ok(block: bytes) -> bool:
    if len(block) < 64 or block[:8] == b"\0" * 8 and block[8:32] == b"\0" * 24:
        return False
    return struct.unpack_from("<Q", block, 0)[0] == fletcher64(block)


def obj_header(block: bytes) -> tuple[int, int, int, int]:
    """(oid, xid, type, subtype)."""
    return struct.unpack_from("<QQII", block, 8)


def jkey_split(k: bytes) -> tuple[int, int]:
    v = struct.unpack_from("<Q", k, 0)[0]
    return v & OBJ_ID_MASK, v >> 60


class Node:
    """A parsed B-tree node: lists of raw keys / values in order."""

    __slots__ = ("addr", "oid", "xid", "subtype", "flags", "level", "keys", "vals", "info")

    def __init__(self, addr: int, block: bytes, fixed: tuple[int, int] | None = None):
        self.addr = addr
        self.oid, self.xid, _t, self.subtype = obj_header(block)
        self.flags, self.level, nkeys = struct.unpack_from("<HHI", block, 32)
        toff, tlen = struct.unpack_from("<HH", block, 40)
        bs = len(block)
        toc = 56 + toff
        kstart = toc + tlen
        vend = bs - (BTREE_INFO_SIZE if self.flags & BTNODE_ROOT else 0)
        self.info = None
        if self.flags & BTNODE_ROOT:
            self.info = struct.unpack_from("<IIIIIIQQ", block, bs - BTREE_INFO_SIZE)
            if self.info[2] and self.info[3]:
                fixed = (self.info[2], self.info[3])
        self.keys: list[bytes] = []
        self.vals: list[bytes] = []
        leaf = self.level == 0
        if nkeys > (bs // 4):
            raise ApfsError("implausible key count")
        if self.flags & BTNODE_FIXED_KV_SIZE:
            if fixed is None:
                raise ApfsError("fixed-size node without key/value sizes")
            ksz, vsz = fixed
            if not leaf:
                vsz = 8
            for i in range(nkeys):
                ko, vo = struct.unpack_from("<HH", block, toc + i * 4)
                if vo == 0xFFFF:
                    continue
                self.keys.append(block[kstart + ko:kstart + ko + ksz])
                self.vals.append(block[vend - vo:vend - vo + vsz])
        else:
            for i in range(nkeys):
                ko, kl, vo, vl = struct.unpack_from("<HHHH", block, toc + i * 8)
                if vo == 0xFFFF:
                    continue
                self.keys.append(block[kstart + ko:kstart + ko + kl])
                self.vals.append(block[vend - vo:vend - vo + vl])

    @property
    def is_leaf(self) -> bool:
        return self.level == 0


def _omap_key(k: bytes) -> tuple[int, int]:
    return struct.unpack_from("<QQ", k, 0)


def fs_key_prefix(k: bytes) -> tuple[int, int]:
    return jkey_split(k)


class Container:
    """An APFS container on a Source (``read_at(offset, n)``)."""

    def __init__(self, src, checkpoint_xid: int | None = None):
        self.src = src
        b0 = src.read_at(0, 4096)
        if len(b0) < 4096 or b0[32:36] != NX_MAGIC:
            raise ApfsError("not an APFS container (NXSB magic missing)")
        self.block_size = struct.unpack_from("<I", b0, 36)[0]
        if self.block_size < 4096 or self.block_size > 65536 or self.block_size & (self.block_size - 1):
            raise ApfsError(f"unsupported APFS block size {self.block_size}")
        self._cache: OrderedDict[int, bytes] = OrderedDict()
        self._node_cache: OrderedDict[tuple, Node] = OrderedDict()
        self.block0 = self.block(0)
        self.block_count = struct.unpack_from("<Q", self.block0, 40)[0]
        self.checkpoints = self._find_checkpoints()
        if not self.checkpoints:
            if not checksum_ok(self.block0):
                raise ApfsError("no valid APFS checkpoint superblock")
            self.checkpoints = [(obj_header(self.block0)[1], 0, self.block0)]
        sel = self.checkpoints[0]
        if checkpoint_xid is not None:
            sel = next((c for c in self.checkpoints if c[0] == checkpoint_xid), None)
            if sel is None:
                raise ApfsError(f"checkpoint xid {checkpoint_xid} not found")
        self.xid, self.nx_addr, self.nx = sel
        self._parse_nx()

    # ------------------------------------------------------------------ blocks
    def block(self, addr: int) -> bytes:
        b = self._cache.get(addr)
        if b is not None:
            self._cache.move_to_end(addr)
            return b
        if addr < 0 or (getattr(self, "block_count", 0) and addr >= self.block_count):
            raise ApfsError(f"block {addr} out of range")
        b = self.src.read_at(addr * self.block_size, self.block_size)
        if len(b) < self.block_size:
            raise ApfsError(f"short read at block {addr}")
        self._cache[addr] = b
        if len(self._cache) > 512:
            self._cache.popitem(last=False)
        return b

    def read_bytes(self, addr: int, length: int) -> bytes:
        return self.src.read_at(addr * self.block_size, length)

    def node(self, addr: int, fixed: tuple[int, int] | None = None, expect_subtype: int | None = None) -> Node:
        key = (addr, fixed)
        n = self._node_cache.get(key)
        if n is not None:
            self._node_cache.move_to_end(key)
            return n
        b = self.block(addr)
        if not checksum_ok(b):
            raise ApfsError(f"B-tree node at block {addr}: bad checksum (encrypted or overwritten)")
        t = obj_header(b)[2] & OBJ_TYPE_MASK
        if t not in (OT_BTREE, OT_BTREE_NODE):
            raise ApfsError(f"block {addr} is not a B-tree node (type {t:#x})")
        if expect_subtype is not None and obj_header(b)[3] != expect_subtype:
            raise ApfsError(f"block {addr}: unexpected B-tree subtype {obj_header(b)[3]:#x}")
        n = Node(addr, b, fixed)
        self._node_cache[key] = n
        if len(self._node_cache) > 2048:
            self._node_cache.popitem(last=False)
        return n

    # ------------------------------------------------------------------ checkpoints
    def _find_checkpoints(self) -> list[tuple[int, int, bytes]]:
        """Valid NX superblocks in the checkpoint descriptor area, newest first: [(xid, block, raw)]."""
        b0 = self.block0
        desc_blocks, _data_blocks, desc_base = struct.unpack_from("<IIQ", b0, 104)
        desc_blocks &= 0x7FFFFFFF
        out = []
        if desc_base & (1 << 63) or not desc_blocks or desc_blocks > 1 << 16:
            return out
        for i in range(desc_blocks):
            try:
                b = self.block(desc_base + i)
            except ApfsError:
                continue
            if b[32:36] != NX_MAGIC or (obj_header(b)[2] & OBJ_TYPE_MASK) != OT_NX_SUPERBLOCK:
                continue
            if not checksum_ok(b):
                continue
            out.append((obj_header(b)[1], desc_base + i, b))
        out.sort(key=lambda x: -x[0])
        return out

    def _parse_nx(self) -> None:
        nx = self.nx
        (self.desc_blocks, self.data_blocks, self.desc_base, self.data_base, _dn, _dtn, self.desc_index,
         self.desc_len, self.data_index, self.data_len, self.spaceman_oid, self.omap_oid, self.reaper_oid,
         _tt, self.max_fs) = struct.unpack_from("<IIQQIIIIIIQQQII", nx, 104)
        self.desc_blocks &= 0x7FFFFFFF
        self.data_blocks &= 0x7FFFFFFF
        self.uuid = nx[72:88]
        self.fs_oids = [o for o in struct.unpack_from("<100Q", nx, 184)[:max(1, min(self.max_fs, 100))] if o]
        self.features, self.ro_compat, self.incompat = struct.unpack_from("<QQQ", nx, 48)
        self.keylocker = struct.unpack_from("<QQ", nx, 1296)
        self._ephemeral: dict[int, int] | None = None
        om = self.block(self.omap_oid)
        if not checksum_ok(om) or (obj_header(om)[2] & OBJ_TYPE_MASK) != OT_OMAP:
            raise ApfsError("container object map is unreadable")
        self.omap_tree = struct.unpack_from("<Q", om, 48)[0]

    def ephemeral_map(self) -> dict[int, int]:
        """oid -> physical address of the ephemeral objects of the selected checkpoint (checkpoint maps)."""
        if self._ephemeral is not None:
            return self._ephemeral
        out: dict[int, int] = {}
        for k in range(self.desc_len):
            addr = self.desc_base + (self.desc_index + k) % max(1, self.desc_blocks)
            try:
                b = self.block(addr)
            except ApfsError:
                continue
            if (obj_header(b)[2] & OBJ_TYPE_MASK) != OT_CHECKPOINT_MAP or not checksum_ok(b):
                continue
            _flags, count = struct.unpack_from("<II", b, 32)
            for i in range(min(count, (self.block_size - 40) // 40)):
                _t, _st, _sz, _pad, _fs, oid, paddr = struct.unpack_from("<IIIIQQQ", b, 40 + i * 40)
                out[oid] = paddr
        self._ephemeral = out
        return out

    # ------------------------------------------------------------------ object maps
    def omap_lookup(self, tree_root: int, oid: int, xid: int) -> int | None:
        """Physical address of virtual object ``oid`` as of transaction ``xid`` (newest version <= xid)."""
        addr = tree_root
        for _depth in range(16):
            n = self.node(addr, (16, 16), expect_subtype=OT_OMAP)
            best = None
            for i, k in enumerate(n.keys):
                ko, kx = _omap_key(k)
                if (ko, kx) <= (oid, xid):
                    best = i
                else:
                    break
            if best is None:
                return None
            if n.is_leaf:
                ko, _kx = _omap_key(n.keys[best])
                if ko != oid:
                    return None
                _flags, _size, paddr = struct.unpack_from("<IIQ", n.vals[best], 0)
                return paddr
            addr = struct.unpack_from("<Q", n.vals[best], 0)[0]
        return None

    def omap_records(self, tree_root: int) -> Iterator[tuple[int, int, int, int]]:
        """All (oid, xid, flags, paddr) of an object map, in key order."""
        for k, v in self.iter_tree(tree_root, (16, 16), physical=True, subtype=OT_OMAP):
            oid, xid = _omap_key(k)
            flags, _size, paddr = struct.unpack_from("<IIQ", v, 0)
            yield oid, xid, flags, paddr

    def iter_tree(self, root: int, fixed=None, physical: bool = True, resolve: Callable[[int], int | None] = None,
                  subtype: int | None = None, lo: Callable[[bytes], bool] | None = None
                  ) -> Iterator[tuple[bytes, bytes]]:
        """In-order (key, value) of a B-tree. Children are physical addresses or virtual oids (``resolve``).
        ``lo(key)`` -> True while a key sorts before the wanted range (used to skip whole subtrees)."""
        stack = [(root, 0)]
        first = True
        while stack:
            addr, idx = stack.pop()
            n = self.node(addr, fixed, expect_subtype=subtype)
            if n.is_leaf:
                for k, v in zip(n.keys, n.vals):
                    if lo is not None and first and lo(k):
                        continue
                    first = False
                    yield k, v
                continue
            start = idx
            if lo is not None and first:
                start = 0
                for i, k in enumerate(n.keys):
                    if lo(k):
                        start = i
                    else:
                        break
            for i in range(len(n.keys) - 1, start - 1, -1):
                child = struct.unpack_from("<Q", n.vals[i], 0)[0]
                if not physical:
                    child = resolve(child)
                    if child is None:
                        raise ApfsError(f"virtual B-tree child oid {struct.unpack_from('<Q', n.vals[i], 0)[0]} "
                                        f"not in the object map")
                stack.append((child, 0))

    # ------------------------------------------------------------------ volumes
    def volume_superblocks(self) -> list[tuple[int, int, bytes]]:
        """[(fs index, physical address, APSB block)] for the selected checkpoint."""
        out = []
        for i, oid in enumerate(self.fs_oids):
            pa = self.omap_lookup(self.omap_tree, oid, self.xid)
            if pa is None:
                continue
            b = self.block(pa)
            if b[32:36] != APSB_MAGIC or not checksum_ok(b):
                continue
            out.append((i, pa, b))
        return out

    def volume(self, index: int) -> "VolumeReader":
        for i, pa, b in self.volume_superblocks():
            if i == index:
                return VolumeReader(self, b, pa)
        raise ApfsError(f"APFS volume {index} not found")

    # ------------------------------------------------------------------ space manager
    def free_block_runs(self) -> Iterator[tuple[int, int]]:
        """(start block, count) runs of blocks the space manager marks free (main device)."""
        sm_addr = self.ephemeral_map().get(self.spaceman_oid)
        if sm_addr is None:
            raise ApfsError("space manager not found in the checkpoint map")
        bs = self.block_size
        sm = self.src.read_at(sm_addr * bs, bs)
        if (obj_header(sm)[2] & OBJ_TYPE_MASK) != OT_SPACEMAN:
            raise ApfsError("space manager object has the wrong type")
        _sbs, bpc, cpc, cibs_per_cab = struct.unpack_from("<IIII", sm, 32)
        block_count, chunk_count, cib_count, cab_count, _free, addr_off = struct.unpack_from("<QQIIQI", sm, 48)
        # the space manager may span several blocks: read enough for the cib/cab address array
        need = addr_off + 8 * (cab_count or cib_count)
        if need > bs:
            sm = self.src.read_at(sm_addr * bs, -(-need // bs) * bs)
        addrs = struct.unpack_from(f"<{cab_count or cib_count}Q", sm, addr_off)
        if cab_count:
            cibs = []
            for ca in addrs:
                cab = self.block(ca)
                _idx, n = struct.unpack_from("<II", cab, 32)
                cibs.extend(struct.unpack_from(f"<{n}Q", cab, 40))
        else:
            cibs = list(addrs)
        from . import free_runs  # local import: avoid a cycle at module import
        for ca in cibs:
            cib = self.block(ca)
            _idx, n = struct.unpack_from("<II", cib, 32)
            for j in range(n):
                _xid, addr, bcount, free_count, bm_addr = struct.unpack_from("<QQIIQ", cib, 40 + j * 32)
                bcount = min(bcount, bpc)
                if free_count == bcount and not bm_addr:
                    yield addr, bcount
                    continue
                if not free_count:
                    continue
                if not bm_addr:
                    continue
                bits = self.block(bm_addr)
                for s, c in free_runs(bits, bcount):
                    yield addr + s, c


class Inode:
    __slots__ = ("id", "parent", "private_id", "ctime", "mtime", "chtime", "atime", "crtime", "internal_flags",
                 "nchildren", "bsd_flags", "uid", "gid", "mode", "name", "size", "alloced", "xid", "added")

    def __init__(self, oid: int, v: bytes, xid: int = 0):
        self.id = oid
        self.xid = xid
        (self.parent, self.private_id, crt, mt, cht, at, self.internal_flags, self.nchildren, _pc, _wgc,
         self.bsd_flags, self.uid, self.gid, self.mode) = struct.unpack_from("<QQQQQQQiIIIIIH", v, 0)
        self.crtime, self.mtime, self.chtime, self.atime = (_ns(crt), _ns(mt), _ns(cht), _ns(at))
        self.ctime = self.chtime
        self.name = None
        self.size = 0
        self.alloced = 0
        self.added = None
        for t, data in xfields(v, 92):
            if t == INO_EXT_TYPE_NAME:
                self.name = data.split(b"\0")[0].decode("utf-8", "replace")
            elif t == INO_EXT_TYPE_DSTREAM and len(data) >= 16:
                self.size, self.alloced = struct.unpack_from("<QQ", data, 0)

    @property
    def is_dir(self) -> bool:
        return (self.mode & S_IFMT) == S_IFDIR

    @property
    def is_link(self) -> bool:
        return (self.mode & S_IFMT) == S_IFLNK

    @property
    def compressed(self) -> bool:
        return bool(self.bsd_flags & UF_COMPRESSED)


def _ns(v: int) -> float | None:
    return v / 1e9 if v else None


def xfields(v: bytes, off: int) -> Iterator[tuple[int, bytes]]:
    if len(v) < off + 4:
        return
    n, used = struct.unpack_from("<HH", v, off)
    hdr = off + 4
    data = hdr + 4 * n
    pos = data
    for i in range(n):
        t, _flags, size = struct.unpack_from("<BBH", v, hdr + 4 * i)
        yield t, v[pos:pos + size]
        pos += (size + 7) & ~7


def parse_drec(k: bytes, v: bytes, hashed: bool) -> tuple[int, str, int, int, float | None]:
    """(parent id, name, file id, dtype, date added)."""
    parent, _t = jkey_split(k)
    if hashed:
        nlh = struct.unpack_from("<I", k, 8)[0]
        nlen = nlh & 0x3FF
        name = k[12:12 + nlen]
    else:
        nlen = struct.unpack_from("<H", k, 8)[0]
        name = k[10:10 + nlen]
    fid, added, flags = struct.unpack_from("<QQH", v, 0)
    return parent, name.split(b"\0")[0].decode("utf-8", "replace"), fid, flags & 0xF, _ns(added)


def parse_xattr_key(k: bytes) -> str:
    nlen = struct.unpack_from("<H", k, 8)[0]
    return k[10:10 + nlen].split(b"\0")[0].decode("utf-8", "replace")


class VolumeReader:
    """One APFS volume at one transaction (current state, or a snapshot via :meth:`snapshot`)."""

    def __init__(self, c: Container, sb: bytes, sb_addr: int, xid: int | None = None, omap_tree: int | None = None,
                 label: str | None = None):
        self.c = c
        self.sb = sb
        self.sb_addr = sb_addr
        self.sb_xid = obj_header(sb)[1]
        self.xid = xid if xid is not None else c.xid
        (self.fs_index, self.features, self.ro_compat, self.incompat) = struct.unpack_from("<IQQQ", sb, 36)
        (self.root_tree_type, _ert, _smt, self.omap_oid, self.root_tree_oid, _extref, self.snap_meta_tree,
         self.revert_xid, _revert_sb, self.next_obj_id, self.num_files, self.num_dirs, self.num_symlinks,
         _other, self.num_snapshots) = struct.unpack_from("<IIIQQQQQQQQQQQQ", sb, 116)
        self.uuid = sb[240:256]
        self.fs_flags = struct.unpack_from("<Q", sb, 264)[0]
        self.name = sb[704:704 + 256].split(b"\0")[0].decode("utf-8", "replace")
        self.role = struct.unpack_from("<H", sb, 964)[0]
        self.formatted_by = sb[272:272 + 32].split(b"\0")[0].decode("utf-8", "replace")
        self.hashed = bool(self.incompat & (APFS_INCOMPAT_CASE_INSENSITIVE | APFS_INCOMPAT_NORMALIZATION_INSENSITIVE))
        self.encrypted = not (self.fs_flags & APFS_FS_UNENCRYPTED)
        self.sealed = bool(self.incompat & APFS_INCOMPAT_SEALED_VOLUME)
        if omap_tree is None:
            om = c.block(self.omap_oid)
            if not checksum_ok(om) or (obj_header(om)[2] & OBJ_TYPE_MASK) != OT_OMAP:
                raise ApfsError(f"volume {self.name!r}: object map unreadable")
            omap_tree = struct.unpack_from("<Q", om, 48)[0]
            self.omap_snap_count = struct.unpack_from("<I", om, 36)[0]
        self.omap_tree = omap_tree
        self.label = label
        self._root_addr: int | None = None

    def resolve(self, oid: int) -> int | None:
        return self.c.omap_lookup(self.omap_tree, oid, self.xid)

    @property
    def root_addr(self) -> int:
        if self._root_addr is None:
            a = self.resolve(self.root_tree_oid)
            if a is None:
                raise ApfsError(f"volume {self.name!r}: file-system tree root not in the object map")
            self._root_addr = a
        return self._root_addr

    def check_readable(self) -> None:
        """Raise ApfsError when the file-system tree cannot be parsed (e.g. software-encrypted metadata)."""
        self.c.node(self.root_addr, None, expect_subtype=OT_FSTREE)

    # ------------------------------------------------------------------ records
    def records(self, oid: int | None = None, rtype: int | None = None) -> Iterator[tuple[bytes, bytes]]:
        """All fs-tree records (in key order), or those of one object id (and type)."""
        if oid is None:
            yield from self.c.iter_tree(self.root_addr, None, physical=False, resolve=self.resolve,
                                        subtype=OT_FSTREE)
            return
        target = (oid, rtype if rtype is not None else 0)

        def lo(k: bytes) -> bool:
            return jkey_split(k) < target
        for k, v in self.c.iter_tree(self.root_addr, None, physical=False, resolve=self.resolve,
                                     subtype=OT_FSTREE, lo=lo):
            o, t = jkey_split(k)
            if o != oid or (rtype is not None and t != rtype):
                if (o, t) > (oid, rtype if rtype is not None else 15):
                    return
                continue
            yield k, v

    def inode(self, oid: int) -> Inode | None:
        for k, v in self.records(oid, APFS_TYPE_INODE):
            return Inode(oid, v, self.xid)
        return None

    def children(self, oid: int) -> Iterator[tuple[str, int, int, float | None]]:
        """(name, file id, dtype, date added) of a directory's entries."""
        for k, v in self.records(oid, APFS_TYPE_DIR_REC):
            _p, name, fid, dt, added = parse_drec(k, v, self.hashed)
            yield name, fid, dt, added

    def extents(self, private_id: int) -> list[tuple[int, int, int]]:
        """[(logical offset, length, physical block)] of a data stream (phys 0 = sparse)."""
        out = []
        for k, v in self.records(private_id, APFS_TYPE_FILE_EXTENT):
            logical = struct.unpack_from("<Q", k, 8)[0]
            len_flags, phys = struct.unpack_from("<QQ", v, 0)
            out.append((logical, len_flags & 0x00FFFFFFFFFFFFFF, phys))
        return out

    def xattrs(self, oid: int) -> dict[str, tuple[int, bytes]]:
        out = {}
        for k, v in self.records(oid, APFS_TYPE_XATTR):
            flags, ln = struct.unpack_from("<HH", v, 0)
            out[parse_xattr_key(k)] = (flags, v[4:4 + ln])
        return out

    # ------------------------------------------------------------------ content
    def read_stream(self, extents: list[tuple[int, int, int]], size: int, off: int, n: int) -> bytes:
        bs = self.c.block_size
        end = min(size, off + n)
        out = bytearray()
        pos = off
        for lo, ln, phys in extents:
            if pos >= end:
                break
            if lo + ln <= pos:
                continue
            if lo > pos:
                gap = min(lo, end) - pos
                out += bytes(gap)
                pos += gap
                if pos >= end:
                    break
            k = min(lo + ln, end) - pos
            if phys:
                chunk = self.c.src.read_at(phys * bs + (pos - lo), k)
                out += chunk + bytes(k - len(chunk))
            else:
                out += bytes(k)
            pos += k
        if pos < end:
            out += bytes(end - pos)
        return bytes(out)

    def xattr_data(self, oid: int, name: str) -> bytes | None:
        x = self.xattrs(oid).get(name)
        if x is None:
            return None
        flags, data = x
        if flags & XATTR_DATA_EMBEDDED:
            return data
        if flags & XATTR_DATA_STREAM and len(data) >= 16:
            xoid, size = struct.unpack_from("<QQ", data, 0)
            return self.read_stream(self.extents(xoid), size, 0, size)
        return None

    def file_content(self, ino: Inode) -> tuple[Callable[[int, int], bytes], int, str | None]:
        """(read_at, size, note) for a file's data fork, decoding decmpfs compression where supported."""
        if ino.compressed:
            hdr = self.xattr_data(ino.id, "com.apple.decmpfs")
            if hdr and hdr[:4] == b"fpmc":
                data, note = decmpfs_decode(hdr, lambda: self.xattr_data(ino.id, "com.apple.ResourceFork"))
                if data is not None:
                    return (lambda o, n: data[o:o + n]), len(data), note
                ext = self.extents(ino.private_id)
                return (lambda o, n: self.read_stream(ext, ino.size, o, n)), ino.size, note
        ext = self.extents(ino.private_id)
        return (lambda o, n: self.read_stream(ext, ino.size, o, n)), ino.size, None

    def symlink_target(self, ino: Inode) -> str | None:
        d = self.xattr_data(ino.id, "com.apple.fs.symlink")
        return d.split(b"\0")[0].decode("utf-8", "replace") if d is not None else None

    # ------------------------------------------------------------------ snapshots
    def snapshots(self) -> list[dict]:
        """[{xid, name, created, changed, sblock}] from the snapshot metadata tree."""
        if not self.snap_meta_tree:
            return []
        out = []
        try:
            for k, v in self.c.iter_tree(self.snap_meta_tree, None, physical=True):
                oid, t = jkey_split(k)
                if t != APFS_TYPE_SNAP_METADATA:
                    continue
                _ert, sblock, create, change, _inum, _ertt, flags, nlen = struct.unpack_from("<QQQQQIIH", v, 0)
                name = v[50:50 + nlen].split(b"\0")[0].decode("utf-8", "replace")
                out.append({"xid": oid, "name": name, "created": _ns(create), "changed": _ns(change),
                            "sblock": sblock, "flags": flags})
        except ApfsError:
            return out
        return sorted(out, key=lambda s: s["xid"])

    def snapshot(self, snap: dict) -> "VolumeReader":
        b = self.c.block(snap["sblock"])
        if b[32:36] != APSB_MAGIC or not checksum_ok(b):
            raise ApfsError(f"snapshot {snap['name']!r}: volume superblock copy is unreadable")
        return VolumeReader(self.c, b, snap["sblock"], xid=snap["xid"], omap_tree=self.omap_tree,
                            label=snap["name"])

    # ------------------------------------------------------------------ whole-tree scan
    def scan(self) -> "TreeIndex":
        return TreeIndex.build(self.records(), self.hashed)


class TreeIndex:
    """One sequential pass over a file-system tree: inodes, directory entries and data-stream ids."""

    def __init__(self):
        self.inodes: dict[int, Inode] = {}
        self.drecs: dict[int, list[tuple[str, int, int, float | None]]] = {}
        self.has_extents: set[int] = set()
        self.xattr_names: dict[int, list[str]] = {}

    @classmethod
    def build(cls, recs: Iterator[tuple[bytes, bytes]], hashed: bool, xid: int = 0) -> "TreeIndex":
        t = cls()
        for k, v in recs:
            oid, typ = jkey_split(k)
            try:
                if typ == APFS_TYPE_INODE:
                    t.inodes[oid] = Inode(oid, v, xid)
                elif typ == APFS_TYPE_DIR_REC:
                    _p, name, fid, dt, added = parse_drec(k, v, hashed)
                    t.drecs.setdefault(oid, []).append((name, fid, dt, added))
                elif typ == APFS_TYPE_FILE_EXTENT:
                    t.has_extents.add(oid)
                elif typ == APFS_TYPE_XATTR:
                    t.xattr_names.setdefault(oid, []).append(parse_xattr_key(k))
            except struct.error:
                continue
        return t


def decmpfs_decode(hdr: bytes, rsrc: Callable[[], bytes | None]) -> tuple[bytes | None, str]:
    """Decode an APFS/HFS+ transparent-compression (decmpfs) file. Returns (data or None, note)."""
    ctype, usize = struct.unpack_from("<IQ", hdr, 4)
    body = hdr[16:]
    try:
        if ctype == 1:
            return body[:usize], "decmpfs type 1 (stored in xattr)"
        if ctype == 3:
            if body[:1] and (body[0] & 0x0F) == 0x0F:
                return body[1:1 + usize], "decmpfs type 3 (stored in xattr)"
            return zlib.decompress(body)[:usize], "decmpfs type 3 (zlib, in xattr)"
        if ctype == 4:
            rf = rsrc()
            if not rf:
                return None, "decmpfs type 4: resource fork missing"
            data_off = struct.unpack_from(">I", rf, 0)[0]
            base = data_off + 4
            n = struct.unpack_from("<I", rf, base)[0]
            out = bytearray()
            for i in range(n):
                o, ln = struct.unpack_from("<II", rf, base + 4 + i * 8)
                chunk = rf[base + o:base + o + ln]
                out += chunk[1:] if chunk[:1] and (chunk[0] & 0x0F) == 0x0F else zlib.decompress(chunk)
            return bytes(out[:usize]), "decmpfs type 4 (zlib, in resource fork)"
    except (zlib.error, struct.error) as e:
        return None, f"decmpfs type {ctype}: decode failed ({e}); stored bytes returned"
    return None, (f"decmpfs compression type {ctype} (LZVN/LZFSE/LZBITMAP) is not decoded by the built-in "
                  f"reader; stored bytes returned")


# ---------------------------------------------------------------------------- recovery (best effort)

def scan_fs_nodes(c: Container, blocks: Iterator[tuple[int, int]], budget_blocks: int,
                  want_oids: Callable[[int], bool] | None = None) -> tuple[list[Node], int]:
    """Valid (checksummed) file-system-tree *leaf* nodes found in the given block runs, up to ``budget_blocks``
    blocks read. Returns (nodes, blocks read)."""
    bs = c.block_size
    found: list[Node] = []
    read = 0
    for start, count in blocks:
        pos = start
        end = start + count
        while pos < end and read < budget_blocks:
            k = min(end - pos, 256, budget_blocks - read)
            data = c.src.read_at(pos * bs, k * bs)
            read += k
            for i in range(len(data) // bs):
                b = data[i * bs:(i + 1) * bs]
                t = struct.unpack_from("<I", b, 24)[0]
                if (t & OBJ_TYPE_MASK) not in (OT_BTREE, OT_BTREE_NODE) or struct.unpack_from("<I", b, 28)[0] != OT_FSTREE:
                    continue
                if t & (OBJ_PHYSICAL | OBJ_EPHEMERAL):
                    continue
                if struct.unpack_from("<H", b, 34)[0] != 0:   # leaf nodes only
                    continue
                if not checksum_ok(b):
                    continue
                oid = obj_header(b)[0]
                if want_oids is not None and not want_oids(oid):
                    continue
                try:
                    found.append(Node(pos + i, b))
                except (ApfsError, struct.error):
                    continue
            pos += k
        if read >= budget_blocks:
            break
    return found, read
