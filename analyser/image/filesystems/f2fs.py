"""F2FS (Flash-Friendly File System: Android ``userdata``, some Linux devices) - pure-Python, read-only parser.

Layout (Linux ``include/linux/f2fs_fs.h``, documented in ``Documentation/filesystems/f2fs.rst``):
superblock (two copies, at byte 1024 of blocks 0 and 1) -> checkpoint packs (two, newest valid wins; their
summary blocks carry the NAT/SIT *journals*, recent updates not yet written to the tables) -> NAT (node id ->
block address, two copies per block selected by the checkpoint's version bitmap) -> node blocks (inodes, direct
and indirect node blocks) -> data blocks. Directories are hashed dentry blocks (or *inline* dentries inside the
inode); small files may be *inline* data inside the inode. SIT holds a valid-block bitmap per segment.

What is read:
* the live tree (all directories, regular files, symlinks), inline data/dentries, direct + indirect addressing,
  the inode's cached extent; timestamps (incl. crtime with ``extra_attr``), uid/gid/mode, i_name / i_pino;
* **deleted entries, best effort** (both are investigative aids; the evidence is the bytes they point at):
  - dentry slots whose bitmap bit is cleared but still hold a plausible name (validated with the f2fs dentry
    hash when the volume is not encrypted / casefolded);
  - inode blocks found by scanning *node* segments (per SIT) that are not reachable from the live tree: stale
    versions of deleted inodes. F2FS inodes store their own name (``i_name``) and parent (``i_pino``), so they
    can usually be put back into their original folder;
* unallocated space = main-area blocks whose SIT valid bit is clear (for carving); file slack per file.

Limits: file-based encryption (Android FBE: names and content are ciphertext without the device keys -> names
are shown hex-encoded and content is ciphertext), F2FS compression (content returned as stored, flagged),
multi-device volumes, zoned devices and Android *sparse* images (convert with simg2img first) are not decoded.
"""
from __future__ import annotations

import struct
import zlib
from array import array
from typing import BinaryIO, Iterator

from .._io import ReaderIO
from ..errors import CorruptImageError, ImageReadError, UnsupportedImageError
from . import ORPHAN_DIR, FileEntry, FileSystem, empty_times, free_runs, merge_runs

MAGIC = 0xF2F52010
SB_OFFSET = 1024
BLK = 4096
NAT_ENTRY_SIZE = 9
NAT_PER_BLOCK = BLK // NAT_ENTRY_SIZE           # 455
SIT_ENTRY_SIZE = 74
SIT_PER_BLOCK = BLK // SIT_ENTRY_SIZE           # 55
DEF_ADDRS_PER_INODE = 923
ADDRS_PER_BLOCK = 1018
NIDS_PER_BLOCK = 1018
DEFAULT_INLINE_XATTR_ADDRS = 50
NR_DENTRY_IN_BLOCK = 214
SIZE_OF_DIR_ENTRY = 11
SLOT_LEN = 8
DENTRY_BITMAP_SIZE = 27
SUM_ENTRY_AREA = 512 * 7                        # 3584
SUM_JOURNAL_SIZE = BLK - 5 - SUM_ENTRY_AREA     # 507
NULL_ADDR, NEW_ADDR, COMPRESS_ADDR = 0, 0xFFFFFFFF, 0xFFFFFFFE

# checkpoint flags
CP_COMPACT_SUM_FLAG = 0x4
CP_LARGE_NAT_BITMAP_FLAG = 0x400
# inode i_inline flags
INLINE_XATTR, INLINE_DATA, INLINE_DENTRY, EXTRA_ATTR = 0x01, 0x02, 0x04, 0x20
# superblock features
F_ENCRYPT, F_EXTRA_ATTR, F_FLEX_INLINE_XATTR, F_CASEFOLD, F_COMPRESSION = 0x1, 0x8, 0x40, 0x1000, 0x2000
FEATURE_NAMES = {0x1: "encrypt", 0x2: "blkzoned", 0x4: "atomic_write", 0x8: "extra_attr", 0x10: "project_quota",
                 0x20: "inode_checksum", 0x40: "flexible_inline_xattr", 0x80: "quota_ino", 0x100: "inode_crtime",
                 0x200: "lost_found", 0x400: "verity", 0x800: "sb_checksum", 0x1000: "casefold",
                 0x2000: "compression", 0x4000: "ro"}
FADVISE_ENCRYPT = 0x04
F2FS_COMPR_FL = 0x04          # i_flags (FS_COMPR_FL)
S_IFMT, S_IFDIR, S_IFREG, S_IFLNK = 0o170000, 0o040000, 0o100000, 0o120000
NODE_SEG_TYPES = (3, 4, 5)    # CURSEG_HOT/WARM/COLD_NODE
DELETED_NOTE = ("deleted (best effort): recovered from a stale F2FS inode block that is no longer referenced by "
                "the live tree; content is read from the block addresses it recorded and may have been "
                "reallocated/overwritten")


def f2fs_crc32(data: bytes, seed: int = MAGIC) -> int:
    """F2FS crc32: little-endian CRC-32 seeded with the F2FS magic and no final inversion."""
    return zlib.crc32(data, seed ^ 0xFFFFFFFF) ^ 0xFFFFFFFF


def _tea_transform(buf: list[int], inp: list[int]) -> None:
    s, b0, b1 = 0, buf[0], buf[1]
    a, b, c, d = inp[0], inp[1], inp[2], inp[3]
    m = 0xFFFFFFFF
    for _ in range(16):
        s = (s + 0x9E3779B9) & m
        b0 = (b0 + ((((b1 << 4) + a) & m) ^ ((b1 + s) & m) ^ (((b1 >> 5) + b) & m))) & m
        b1 = (b1 + ((((b0 << 4) + c) & m) ^ ((b0 + s) & m) ^ (((b0 >> 5) + d) & m))) & m
    buf[0] = (buf[0] + b0) & m
    buf[1] = (buf[1] + b1) & m


def _str2hashbuf(msg: bytes, num: int) -> list[int]:
    ln = len(msg)   # remaining name length (the kernel pads with it, then hashes at most num*4 bytes)
    pad = (ln | (ln << 8)) & 0xFFFFFFFF
    pad = (pad | (pad << 16)) & 0xFFFFFFFF
    out: list[int] = []
    val = pad
    ln = min(ln, num * 4)
    for i in range(ln):
        if i % 4 == 0:
            val = pad
        val = (msg[i] + (val << 8)) & 0xFFFFFFFF
        if i % 4 == 3:
            out.append(val)
            val = pad
            num -= 1
    num -= 1
    if num >= 0:
        out.append(val)
    while num > 0:
        num -= 1
        out.append(pad)
    return out


def dentry_hash(name: bytes) -> int:
    """f2fs_dentry_hash() for non-casefolded, unencrypted names (TEA, as in fs/f2fs/hash.c)."""
    if name in (b".", b".."):
        return 0
    buf = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476]
    p = name
    while True:
        _tea_transform(buf, _str2hashbuf(p, 4))
        if len(p) <= 16:
            break
        p = p[16:]
    return buf[0] & 0xFFFFFFFF


def _test_bit_msb(bitmap: bytes, nr: int) -> bool:
    i = nr >> 3
    return i < len(bitmap) and bool(bitmap[i] & (0x80 >> (nr & 7)))


def _test_bit_le(bitmap: bytes, nr: int) -> bool:
    i = nr >> 3
    return i < len(bitmap) and bool(bitmap[i] & (1 << (nr & 7)))


def _t(sec: int, nsec: int = 0) -> float | None:
    return float(sec) + nsec / 1e9 if sec else None


def _display_name(raw: bytes, encrypted: bool) -> tuple[str, bool]:
    """(display name, decoded_ok). Encrypted / undecodable names are shown hex-encoded."""
    if not encrypted:
        try:
            s = raw.decode("utf-8")
            if s and "/" not in s and "\0" not in s:
                return s, True
        except UnicodeDecodeError:
            pass
    return "[enc]" + raw.hex() if encrypted else raw.decode("utf-8", "replace").replace("/", "_"), False


class Inode:
    """Parsed f2fs_inode node block (only what the reader needs)."""

    __slots__ = ("nid", "blkaddr", "mode", "advise", "inline", "uid", "gid", "links", "size", "blocks", "atime",
                 "ctime", "mtime", "crtime", "generation", "flags", "pino", "namelen", "name_raw", "ext",
                 "addrs", "nids", "extra_isize", "inline_xattr_addrs", "cp_ver", "raw")

    def __init__(self, blk: bytes, nid: int, blkaddr: int, flex_xattr: bool):
        self.raw = blk
        self.nid = nid
        self.blkaddr = blkaddr
        (self.mode, self.advise, self.inline, self.uid, self.gid, self.links, self.size, self.blocks,
         atime, ctime, mtime, an, cn, mn, self.generation, _depth, _xnid, self.flags, self.pino,
         self.namelen) = struct.unpack_from("<HBBIIIQQQQQIIIIIIIII", blk, 0)
        self.atime, self.ctime, self.mtime = _t(atime, an), _t(ctime, cn), _t(mtime, mn)
        self.name_raw = blk[92:92 + min(self.namelen, 255)]
        self.ext = struct.unpack_from("<III", blk, 348)    # (fofs, blk, len)
        extra = 0
        xattr_addrs = 0
        self.crtime = None
        if self.inline & EXTRA_ATTR:
            extra, ixs = struct.unpack_from("<HH", blk, 360)
            if extra % 4 or extra > 200:
                extra = 0
            if extra >= 24:
                self.crtime = _t(*struct.unpack_from("<QI", blk, 372))
            if self.inline & INLINE_XATTR:
                xattr_addrs = ixs if flex_xattr else DEFAULT_INLINE_XATTR_ADDRS
        elif self.inline & INLINE_XATTR:
            xattr_addrs = DEFAULT_INLINE_XATTR_ADDRS
        self.extra_isize = extra
        self.inline_xattr_addrs = xattr_addrs
        n_addrs = max(0, DEF_ADDRS_PER_INODE - extra // 4 - xattr_addrs)
        self.addrs = array("I", blk[360 + extra:360 + extra + 4 * n_addrs])
        self.nids = struct.unpack_from("<5I", blk, 4052)
        self.cp_ver = struct.unpack_from("<Q", blk, 4072 + 12)[0]

    @property
    def is_dir(self) -> bool:
        return (self.mode & S_IFMT) == S_IFDIR

    @property
    def is_link(self) -> bool:
        return (self.mode & S_IFMT) == S_IFLNK

    @property
    def encrypted(self) -> bool:
        return bool(self.advise & FADVISE_ENCRYPT)

    def inline_area(self) -> bytes:
        """Inline data / inline dentry region (MAX_INLINE_DATA bytes)."""
        cur = DEF_ADDRS_PER_INODE - self.extra_isize // 4
        n = 4 * max(0, cur - self.inline_xattr_addrs - 1)
        start = 360 + self.extra_isize + 4
        return self.raw[start:start + n]


def parse_node_footer(blk: bytes) -> tuple[int, int, int, int, int]:
    """(nid, ino, flag, cp_ver, next_blkaddr)."""
    return struct.unpack_from("<IIIQI", blk, 4072)


def iter_dentries(bitmap: bytes, dentries: bytes, names: bytes, nr: int, deleted: bool = False
                  ) -> Iterator[tuple[int, int, int, bytes, int]]:
    """(slot, ino, file_type, raw name, hash) of used slots (or, with ``deleted``, of *cleared* slots that still
    hold a dentry-shaped record; the caller validates them)."""
    i = 0
    while i < nr:
        used = _test_bit_le(bitmap, i)
        h, ino, nlen, ftype = struct.unpack_from("<IIHB", dentries, i * SIZE_OF_DIR_ENTRY)
        slots = max(1, (nlen + SLOT_LEN - 1) // SLOT_LEN)
        if used and not deleted:
            if 0 < nlen <= 255 and i + slots <= nr:
                yield i, ino, ftype, names[i * SLOT_LEN:i * SLOT_LEN + nlen], h
                i += slots
                continue
            i += 1
            continue
        if deleted and not used and 0 < nlen <= 255 and ino and i + slots <= nr and ftype <= 7:
            if not any(_test_bit_le(bitmap, j) for j in range(i + 1, i + slots)):
                yield i, ino, ftype, names[i * SLOT_LEN:i * SLOT_LEN + nlen], h
                i += slots
                continue
        i += 1


class F2fsFileSystem(FileSystem):
    fs_type = "f2fs"
    experimental = True

    def __init__(self, volume):
        super().__init__(volume)
        self.src = volume.source
        sb = None
        for off in (SB_OFFSET, BLK + SB_OFFSET):
            b = self.src.read_at(off, 3072)
            if len(b) >= 3072 and struct.unpack_from("<I", b, 0)[0] == MAGIC:
                sb = b
                break
        if sb is None:
            raise CorruptImageError(f"F2FS superblock not found on volume {volume.id}", path=volume.image.path,
                                    offset=volume.offset, where=volume.id)
        self._sb = sb
        (self.major, self.minor, log_sector, log_spb, log_bs, self.log_bps, segs_per_sec, secs_per_zone,
         _cko, self.block_count, self.section_count, self.segment_count, self.seg_ckpt, self.seg_sit, self.seg_nat,
         self.seg_ssa, self.seg_main, self.seg0, self.cp_blkaddr, self.sit_blkaddr, self.nat_blkaddr,
         self.ssa_blkaddr, self.main_blkaddr, self.root_ino, _node_ino, _meta_ino) = \
            struct.unpack_from("<HHIIIIIIIQIIIIIIIIIIIIIIII", sb, 4)
        if log_bs != 12:
            raise UnsupportedImageError(f"F2FS block size 2^{log_bs} is not supported (only 4096)")
        self.bps = 1 << self.log_bps
        self.cp_payload = struct.unpack_from("<I", sb, 1664)[0]
        self.features = struct.unpack_from("<I", sb, 2180)[0]
        self.flex_xattr = bool(self.features & F_FLEX_INLINE_XATTR)
        self.fs_encrypt = bool(self.features & F_ENCRYPT)
        self.casefold = bool(self.features & F_CASEFOLD)
        label = sb[124:124 + 1024].decode("utf-16-le", "replace").split("\0")[0]
        self._load_checkpoint()
        self._load_journals()
        self._nat_cache: dict[int, bytes] = {}
        self._sit: list[tuple[int, int, bytes]] | None = None
        version = sb[1668:1668 + 256].split(b"\0")[0].decode("latin-1", "replace")
        self.info = {"label": label or None, "version": f"{self.major}.{self.minor}", "block_size": BLK,
                     "blocks": self.block_count, "segments_main": self.seg_main, "checkpoint_version": self.cp_ver,
                     "checkpoint_pack": self.cp_pack, "features": [n for b, n in FEATURE_NAMES.items()
                                                                   if self.features & b],
                     "created_by": version or None, "experimental": True, "unallocated_supported": True,
                     "deleted_recovery": "best effort (stale inode blocks in node segments, cleared dentry slots)"}
        if self.fs_encrypt:
            self.info["note"] = ("encryption feature enabled: file-based-encrypted directories show hex-encoded "
                                 "names and ciphertext content (keys are not available)")
        self._walk_index: dict | None = None

    # ------------------------------------------------------------------ low-level reads
    def _blk(self, addr: int) -> bytes:
        if addr <= 0 or addr >= self.block_count:
            raise ImageReadError(f"F2FS block address {addr} out of range on volume {self.volume.id}",
                                 path=self.volume.image.path, offset=addr * BLK, where=self.volume.id)
        b = self.src.read_at(addr * BLK, BLK)
        if len(b) < BLK:
            b = b + bytes(BLK - len(b))
        return b

    def _load_checkpoint(self) -> None:
        best = None
        for pack, base in enumerate((self.cp_blkaddr, self.cp_blkaddr + self.bps)):
            try:
                h = self._blk(base)
            except ImageReadError:
                continue
            ver = struct.unpack_from("<Q", h, 0)[0]
            total = struct.unpack_from("<I", h, 136)[0]
            csum_off = struct.unpack_from("<I", h, 164)[0]
            if not total or total > self.bps or not ver:
                continue
            if 0 < csum_off <= BLK - 4 and f2fs_crc32(h[:csum_off]) != struct.unpack_from("<I", h, csum_off)[0]:
                continue
            try:
                f = self._blk(base + total - 1)
            except ImageReadError:
                continue
            if struct.unpack_from("<Q", f, 0)[0] != ver:
                continue
            if best is None or ver > best[0]:
                best = (ver, pack, base, h)
        if best is None:
            raise CorruptImageError(f"F2FS: no valid checkpoint pack on volume {self.volume.id}",
                                    path=self.volume.image.path, where=self.volume.id)
        self.cp_ver, self.cp_pack, self.cp_base, cp = best
        self._cp = cp
        self.cp_flags = struct.unpack_from("<I", cp, 132)[0]
        self.cp_start_sum = struct.unpack_from("<I", cp, 140)[0]
        sit_sz, nat_sz = struct.unpack_from("<II", cp, 156)
        bm = cp[192:]
        if self.cp_flags & CP_LARGE_NAT_BITMAP_FLAG:
            self.nat_bitmap = bm[4:4 + nat_sz]
            self.sit_bitmap = bm[4 + nat_sz:4 + nat_sz + sit_sz]
        elif self.cp_payload:
            self.nat_bitmap = bm[:nat_sz]
            payload = b"".join(self._blk(self.cp_base + 1 + i) for i in range(self.cp_payload))
            self.sit_bitmap = payload[:sit_sz]
        else:
            self.sit_bitmap = bm[:sit_sz]
            self.nat_bitmap = bm[sit_sz:sit_sz + nat_sz]
        self.cur_node_seg = struct.unpack_from("<8I", cp, 36)
        self.cur_data_seg = struct.unpack_from("<8I", cp, 84)

    def _load_journals(self) -> None:
        self.nat_journal: dict[int, tuple[int, int, int]] = {}
        self.sit_journal: dict[int, bytes] = {}
        start = self.cp_base + self.cp_start_sum
        try:
            if self.cp_flags & CP_COMPACT_SUM_FLAG:
                b = self._blk(start)
                nat_j, sit_j = b[:SUM_JOURNAL_SIZE], b[SUM_JOURNAL_SIZE:2 * SUM_JOURNAL_SIZE]
            else:
                nat_j = self._blk(start)[SUM_ENTRY_AREA:SUM_ENTRY_AREA + SUM_JOURNAL_SIZE]
                sit_j = self._blk(start + 2)[SUM_ENTRY_AREA:SUM_ENTRY_AREA + SUM_JOURNAL_SIZE]
        except ImageReadError:
            return
        n = struct.unpack_from("<H", nat_j, 0)[0]
        for i in range(min(n, (SUM_JOURNAL_SIZE - 2) // 13)):
            nid, ver, ino, addr = struct.unpack_from("<IBII", nat_j, 2 + i * 13)
            self.nat_journal[nid] = (ver, ino, addr)
        n = struct.unpack_from("<H", sit_j, 0)[0]
        for i in range(min(n, (SUM_JOURNAL_SIZE - 2) // 78)):
            segno = struct.unpack_from("<I", sit_j, 2 + i * 78)[0]
            self.sit_journal[segno] = sit_j[6 + i * 78:6 + i * 78 + SIT_ENTRY_SIZE]

    def nat_lookup(self, nid: int) -> tuple[int, int]:
        """(ino, block address) of node ``nid`` per the current NAT (journal first)."""
        j = self.nat_journal.get(nid)
        if j is not None:
            return j[1], j[2]
        block_off = nid // NAT_PER_BLOCK
        blk = self._nat_cache.get(block_off)
        if blk is None:
            addr = self.nat_blkaddr + (block_off << 1) - (block_off & (self.bps - 1))
            if _test_bit_msb(self.nat_bitmap, block_off):
                addr += self.bps
            blk = self._blk(addr)
            if len(self._nat_cache) > 4096:
                self._nat_cache.clear()
            self._nat_cache[block_off] = blk
        _ver, ino, addr = struct.unpack_from("<BII", blk, (nid % NAT_PER_BLOCK) * NAT_ENTRY_SIZE)
        return ino, addr

    def _node(self, nid: int) -> tuple[bytes, int] | None:
        _ino, addr = self.nat_lookup(nid)
        if addr in (NULL_ADDR, NEW_ADDR) or addr >= self.block_count:
            return None
        blk = self._blk(addr)
        if parse_node_footer(blk)[0] != nid:
            return None
        return blk, addr

    def inode(self, ino: int) -> Inode | None:
        n = self._node(ino)
        if n is None:
            return None
        blk, addr = n
        nid, fino, _flag, _cpv, _nx = parse_node_footer(blk)
        if fino != ino:
            return None
        return Inode(blk, ino, addr, self.flex_xattr)

    # ------------------------------------------------------------------ SIT
    def sit_entries(self) -> list[tuple[int, int, bytes]]:
        """[(valid block count, segment type, 64-byte valid map)] for every main-area segment."""
        if self._sit is not None:
            return self._sit
        out = []
        sit_blocks = (self.seg_sit >> 1) << self.log_bps
        cache: dict[int, bytes] = {}
        for segno in range(self.seg_main):
            raw = self.sit_journal.get(segno)
            if raw is None:
                off = segno // SIT_PER_BLOCK
                blk = cache.get(off)
                if blk is None:
                    addr = self.sit_blkaddr + off
                    if _test_bit_msb(self.sit_bitmap, off):
                        addr += sit_blocks
                    try:
                        blk = self._blk(addr)
                    except ImageReadError:
                        blk = bytes(BLK)
                    cache = {off: blk}
                raw = blk[(segno % SIT_PER_BLOCK) * SIT_ENTRY_SIZE:(segno % SIT_PER_BLOCK + 1) * SIT_ENTRY_SIZE]
            vb = struct.unpack_from("<H", raw, 0)[0]
            out.append((vb & 0x3FF, vb >> 10, raw[2:66]))
        self._sit = out
        return out

    def block_in_use(self, addr: int) -> bool | None:
        if addr < self.main_blkaddr:
            return None
        rel = addr - self.main_blkaddr
        segno, off = rel >> self.log_bps, rel & (self.bps - 1)
        sit = self.sit_entries()
        if segno >= len(sit):
            return None
        return _test_bit_msb(sit[segno][2], off)

    # ------------------------------------------------------------------ block maps
    def _node_addrs(self, nid: int) -> array:
        n = self._node(nid) if nid else None
        if n is None:
            return array("I", bytes(4 * ADDRS_PER_BLOCK))
        return array("I", n[0][:4 * ADDRS_PER_BLOCK])

    def _node_nids(self, nid: int) -> tuple:
        n = self._node(nid) if nid else None
        if n is None:
            return (0,) * NIDS_PER_BLOCK
        return struct.unpack_from(f"<{NIDS_PER_BLOCK}I", n[0], 0)

    def block_map(self, ino: Inode, nblocks: int) -> array:
        """Physical block address of each of the first ``nblocks`` logical blocks (0 = hole)."""
        out = array("I", ino.addrs[:nblocks])
        need = nblocks - len(out)
        d1, d2, i1, i2, di = ino.nids
        for nid in (d1, d2):
            if need <= 0:
                break
            a = self._node_addrs(nid)[:need]
            out.extend(a)
            need -= len(a)
        for nid in (i1, i2):
            if need <= 0:
                break
            for sub in self._node_nids(nid):
                if need <= 0:
                    break
                a = self._node_addrs(sub)[:min(need, ADDRS_PER_BLOCK)]
                out.extend(a)
                need -= len(a)
        if need > 0 and di:
            for mid in self._node_nids(di):
                if need <= 0:
                    break
                for sub in self._node_nids(mid):
                    if need <= 0:
                        break
                    a = self._node_addrs(sub)[:min(need, ADDRS_PER_BLOCK)]
                    out.extend(a)
                    need -= len(a)
        if len(out) < nblocks:
            out.extend(array("I", bytes(4 * (nblocks - len(out)))))
        return out

    def _data_reader(self, ino: Inode, size: int, label: str) -> BinaryIO:
        if ino.inline & INLINE_DATA:
            data = ino.inline_area()[:size]
            return ReaderIO(lambda o, n: data[o:o + n], len(data), name=label)
        nblocks = (size + BLK - 1) // BLK
        bmap = self.block_map(ino, nblocks)
        src = self.src

        def read_at(off: int, n: int) -> bytes:
            out = bytearray()
            end = min(size, off + n)
            while off < end:
                bi, bo = divmod(off, BLK)
                k = min(BLK - bo, end - off)
                a = bmap[bi] if bi < len(bmap) else 0
                if a in (NULL_ADDR, NEW_ADDR, COMPRESS_ADDR) or a >= self.block_count:
                    out += bytes(k)
                else:
                    with self.lock:
                        chunk = src.read_at(a * BLK + bo, k)
                    out += chunk + bytes(k - len(chunk))
                off += k
            return bytes(out)
        return ReaderIO(read_at, size, name=label)

    # ------------------------------------------------------------------ directories
    def _dir_entries(self, d: Inode, deleted: bool = False) -> Iterator[tuple[int, int, bytes, int]]:
        """(ino, file_type, raw name, hash) of a directory's entries (or of its deleted-looking slots)."""
        if d.inline & INLINE_DENTRY:
            area = d.inline_area()
            mx = len(area)
            nr = mx * 8 // ((SIZE_OF_DIR_ENTRY + SLOT_LEN) * 8 + 1)
            bm = (nr + 7) // 8
            res = mx - ((SIZE_OF_DIR_ENTRY + SLOT_LEN) * nr + bm)
            dent_off = bm + res
            names_off = dent_off + nr * SIZE_OF_DIR_ENTRY
            for _s, ino, ft, nm, h in iter_dentries(area[:bm], area[dent_off:names_off],
                                                   area[names_off:names_off + nr * SLOT_LEN], nr, deleted):
                yield ino, ft, nm, h
            return
        nblocks = (d.size + BLK - 1) // BLK
        if nblocks > 1 << 20:
            nblocks = 1 << 20
        for a in self.block_map(d, nblocks):
            if a in (NULL_ADDR, NEW_ADDR, COMPRESS_ADDR) or a >= self.block_count:
                continue
            try:
                b = self._blk(a)
            except ImageReadError:
                continue
            dent_off = DENTRY_BITMAP_SIZE + 3
            names_off = dent_off + NR_DENTRY_IN_BLOCK * SIZE_OF_DIR_ENTRY
            for _s, ino, ft, nm, h in iter_dentries(b[:DENTRY_BITMAP_SIZE], b[dent_off:names_off],
                                                   b[names_off:names_off + NR_DENTRY_IN_BLOCK * SLOT_LEN],
                                                   NR_DENTRY_IN_BLOCK, deleted):
                yield ino, ft, nm, h

    # ------------------------------------------------------------------ entries
    def _make(self, ino: Inode, path: str, name: str, parent: int | None, *, deleted: bool = False,
              orphan: bool = False, note: str | None = None, extra_key: dict | None = None) -> FileEntry:
        times = empty_times()
        times["created"] = ino.crtime
        times["modified"] = ino.mtime
        times["accessed"] = ino.atime
        times["changed"] = ino.ctime
        link = None
        notes = [note] if note else []
        if ino.is_link and not ino.encrypted:
            try:
                link = self._data_reader(ino, min(ino.size, 4096), "link").read().split(b"\0")[0].decode(
                    "utf-8", "replace")
            except Exception:  # noqa: BLE001
                link = None
        if ino.encrypted:
            notes.append("F2FS file-based encryption: content is ciphertext (no keys)")
        if ino.flags & F2FS_COMPR_FL:
            notes.append("F2FS-compressed: content is returned as stored (compressed clusters not decoded)")
        if ino.inline & INLINE_DATA:
            notes.append("inline data (stored inside the inode)")
        key = {"ino": ino.nid}
        if deleted:
            key["node"] = ino.blkaddr
        if link is not None:
            key["link"] = link
        if extra_key:
            key.update(extra_key)
        extra = {"mode": ino.mode, "uid": ino.uid, "gid": ino.gid, "links": ino.links, "generation": ino.generation,
                 "i_pino": ino.pino, "node_block": ino.blkaddr, "node_cp_ver": ino.cp_ver}
        if ino.name_raw:
            extra["i_name"] = _display_name(ino.name_raw, ino.encrypted)[0]
        if ino.encrypted:
            extra["encrypted"] = True
        size = 0 if ino.is_dir else (len(link.encode()) if link is not None else ino.size)
        return FileEntry(self, key, path, name, is_dir=ino.is_dir, size=size, allocated=not deleted,
                         deleted=deleted, times=times,
                         ids={"mft_entry": None, "mft_sequence": None, "inode": ino.nid, "parent_ref": parent},
                         attributes=ino.mode, link_target=link, resident=bool(ino.inline & INLINE_DATA),
                         orphan=orphan, note="; ".join(notes) or None, extra=extra)

    def walk(self, include_deleted: bool = True) -> Iterator[FileEntry]:
        root = self.inode(self.root_ino)
        if root is None:
            raise CorruptImageError(f"F2FS root inode {self.root_ino} unreadable on volume {self.volume.id}",
                                    path=self.volume.image.path, where=self.volume.id)
        live: dict[int, int] = {self.root_ino: root.generation}   # ino -> generation
        live_blk: dict[int, int] = {self.root_ino: root.blkaddr}
        dir_paths: dict[int, str] = {self.root_ino: "/"}
        paths: set[str] = set()
        deleted_slots: list[tuple[int, int, bytes, int]] = []   # (parent ino, ino, raw name, hash)
        stack = [(root, "/", frozenset([self.root_ino]))]
        while stack:
            d, dpath, anc = stack.pop()
            kids = []
            try:
                with self.lock:
                    ents = list(self._dir_entries(d))
                    if include_deleted:
                        deleted_slots.extend((d.nid, i, nm, h) for i, _ft, nm, h in self._dir_entries(d, True))
            except ImageReadError as ex:
                nm = "[unreadable directory]"
                yield FileEntry(self, {"virtual": True}, self.join(dpath, nm), nm, is_dir=False, size=0,
                                virtual=True, note=f"directory blocks could not be read: {ex}")
                continue
            for cino, _ft, raw, _h in ents:
                if raw in (b".", b".."):
                    continue
                try:
                    with self.lock:
                        ci = self.inode(cino)
                except ImageReadError:
                    ci = None
                name, _ok = _display_name(raw, d.encrypted)
                path = self.join(dpath, name)
                if ci is None:
                    nm = name
                    yield FileEntry(self, {"virtual": True}, path, nm, is_dir=False, size=0, virtual=True,
                                    ids={"mft_entry": None, "mft_sequence": None, "inode": cino,
                                         "parent_ref": d.nid},
                                    note=f"directory entry points to inode {cino}, which could not be read")
                    continue
                live[cino] = ci.generation
                live_blk[cino] = ci.blkaddr
                paths.add(path)
                fe = self._make(ci, path, name, d.nid)
                yield fe
                if ci.is_dir and cino not in anc:
                    dir_paths[cino] = path
                    kids.append((ci, path, anc | {cino}))
            stack.extend(reversed(kids))
        if include_deleted:
            yield from self._deleted(live, live_blk, dir_paths, paths, deleted_slots)

    # ------------------------------------------------------------------ deleted (best effort)
    def scan_node_blocks(self) -> dict[int, list[Inode]]:
        """Stale inode-block versions per nid: blocks with a clear SIT valid bit in node segments (per SIT segment
        type, plus the current node segments), newest checkpoint version first (at most 8 per nid)."""
        found: dict[int, list[Inode]] = {}
        sit = self.sit_entries()
        node_segs = {s for s in self.cur_node_seg[:3] if s < self.seg_main}
        for segno, (_vb, typ, _vm) in enumerate(sit):
            if typ in NODE_SEG_TYPES:
                node_segs.add(segno)
        scanned = 0
        for segno in sorted(node_segs):
            base = self.main_blkaddr + segno * self.bps
            # only blocks whose SIT valid bit is clear can hold stale (superseded / deleted) inode versions
            for start, cnt in free_runs(sit[segno][2], self.bps, msb_first=True):
                try:
                    with self.lock:
                        seg = self.src.read_at((base + start) * BLK, cnt * BLK)
                except ImageReadError:
                    continue
                scanned += cnt
                for i in range(len(seg) // BLK):
                    blk = seg[i * BLK:(i + 1) * BLK]
                    nid, ino, flag, cpv, _nx = parse_node_footer(blk)
                    if nid != ino or not nid or (flag >> 3) != 0 or cpv == 0:
                        continue
                    mode = struct.unpack_from("<H", blk, 0)[0]
                    if (mode & S_IFMT) not in (S_IFDIR, S_IFREG, S_IFLNK) or \
                            struct.unpack_from("<I", blk, 88)[0] > 255:
                        continue
                    try:
                        found.setdefault(nid, []).append(Inode(blk, nid, base + start + i, self.flex_xattr))
                    except struct.error:
                        continue
        self.info["deleted_scan"] = {"node_segments": len(node_segs), "stale_blocks_read": scanned,
                                     "inode_versions": sum(len(v) for v in found.values())}
        for nid, vs in found.items():
            vs.sort(key=lambda x: (-x.cp_ver, x.blkaddr))
            del vs[8:]
        return found

    @staticmethod
    def _pick_version(vs: list[Inode]) -> tuple[Inode, str | None]:
        """Newest version; if it was truncated (size 0 / no addresses) and an older version of the same inode
        generation still records data, prefer that one and say so."""
        top = vs[0]
        if top.is_dir or (top.size and (top.inline & INLINE_DATA or any(top.addrs) or any(top.nids))):
            return top, None
        for v in vs[1:]:
            if v.generation == top.generation and v.size and (v.inline & INLINE_DATA or any(v.addrs) or any(v.nids)):
                return v, (f"newest inode version (checkpoint version {top.cp_ver}) was truncated; size and "
                           f"block addresses taken from the older version {v.cp_ver}")
        return top, None

    def _deleted(self, live: dict[int, int], live_blk: dict[int, int], dir_paths: dict[int, str], paths: set[str],
                 slots: list[tuple[int, int, bytes, int]]) -> Iterator[FileEntry]:
        stale: dict[int, Inode] = {}
        picked_note: dict[int, str] = {}
        try:
            for n, vs in self.scan_node_blocks().items():
                if n in live:
                    # nid reused by a live inode: an older inode generation in a stale block is a deleted file
                    vs = [v for v in vs if v.generation != live[n] and v.blkaddr != live_blk.get(n)]
                    if not vs:
                        continue
                v, why = self._pick_version(vs)
                stale[n] = v
                if why:
                    picked_note[n] = why
        except ImageReadError:
            pass
        # dentry evidence: a cleared slot naming an inode
        slot_by_ino: dict[int, tuple[int, bytes]] = {}
        for parent, ino, raw, h in slots:
            enc = self.fs_encrypt or self.casefold
            if not enc:
                try:
                    raw.decode("utf-8")
                except UnicodeDecodeError:
                    continue
                if dentry_hash(raw) != h:
                    continue
            slot_by_ino.setdefault(ino, (parent, raw))
        rec_paths: dict[int, str] = {}

        def parent_path(pino: int, depth: int = 0) -> str | None:
            if pino in dir_paths:
                return dir_paths[pino]
            if pino in rec_paths:
                return rec_paths[pino]
            i = stale.get(pino)
            if i is None or depth > 64 or not i.is_dir:
                return None
            pp = parent_path(i.pino, depth + 1)
            if pp is None:
                return None
            nm, _ = _display_name(i.name_raw, i.encrypted)
            rec_paths[pino] = self._unique(self.join(pp, nm), pino, paths)
            return rec_paths[pino]

        orphan_emitted = False
        order = sorted(stale.values(), key=lambda i: (not i.is_dir, i.nid))
        emitted: set[int] = set()
        for i in order:
            pino, raw = i.pino, i.name_raw
            s = slot_by_ino.get(i.nid)
            if s is not None:
                pino, raw = s[0], s[1] if s[1] else raw
            if not raw:
                raw = f"inode-{i.nid}".encode()
            name, _ = _display_name(raw, i.encrypted)
            pp = parent_path(pino)
            orphan = pp is None
            if orphan:
                if not orphan_emitted:
                    orphan_emitted = True
                    yield self.orphan_dir_entry()
                pp = "/" + ORPHAN_DIR
            if i.is_dir and i.nid in rec_paths:
                path = rec_paths[i.nid]
            else:
                path = self._unique(self.join(pp, name), i.nid, paths)
                if i.is_dir:
                    rec_paths[i.nid] = path
            note = DELETED_NOTE + (f"; node block {i.blkaddr}, checkpoint version {i.cp_ver}")
            if i.nid in picked_note:
                note += "; " + picked_note[i.nid]
            if i.nid in live:
                note += f"; inode number {i.nid} has since been reused by a live file (older generation)"
            if s is not None:
                note += "; name confirmed by a cleared directory-entry slot"
            if not i.is_dir and i.size and not (i.inline & INLINE_DATA):
                reused = self._reuse_note(i)
                if reused:
                    note += "; " + reused
            emitted.add(i.nid)
            yield self._make(i, path, name, pino, deleted=True, orphan=orphan, note=note)
        # cleared dentry slots whose inode was not recovered: the name is the only evidence
        for ino, (parent, raw) in sorted(slot_by_ino.items()):
            if ino in emitted or ino in live:
                continue
            pp = dir_paths.get(parent) or rec_paths.get(parent)
            if pp is None:
                continue
            name, _ = _display_name(raw, self.fs_encrypt)
            path = self._unique(self.join(pp, name), ino, paths)
            yield FileEntry(self, {"virtual": True}, path, name, is_dir=False, size=0, allocated=False,
                            deleted=True, virtual=True,
                            ids={"mft_entry": None, "mft_sequence": None, "inode": ino, "parent_ref": parent},
                            note="deleted directory entry (name only): the slot is cleared and no inode block "
                                 "for it was found; content is not recoverable from metadata (try carving)")

    def _reuse_note(self, i: Inode) -> str | None:
        try:
            bmap = self.block_map(i, min((i.size + BLK - 1) // BLK, 4096))
        except ImageReadError:
            return None
        used = sum(1 for a in bmap if a not in (NULL_ADDR, NEW_ADDR, COMPRESS_ADDR) and self.block_in_use(a))
        total = sum(1 for a in bmap if a not in (NULL_ADDR, NEW_ADDR, COMPRESS_ADDR))
        if not total:
            return "no block addresses recorded (content not recoverable from metadata)"
        if used:
            return f"{used} of {total} data blocks are now allocated to other data (content likely overwritten)"
        return f"all {total} data blocks are currently unallocated"

    @staticmethod
    def _unique(path: str, ino: int, paths: set[str]) -> str:
        if path in paths:
            path = f"{path} (deleted #{ino})"
        paths.add(path)
        return path

    # ------------------------------------------------------------------ content
    def _inode_for_key(self, key: dict) -> Inode:
        if key.get("virtual"):
            raise UnsupportedImageError("virtual entry has no content")
        ino = int(key["ino"])
        with self.lock:
            if key.get("node"):
                blk = self._blk(int(key["node"]))
                nid, fino, *_ = parse_node_footer(blk)
                if nid != ino or fino != ino:
                    raise CorruptImageError(f"F2FS node block {key['node']} no longer holds inode {ino}",
                                            path=self.volume.image.path, where=self.volume.id)
                return Inode(blk, ino, int(key["node"]), self.flex_xattr)
            i = self.inode(ino)
        if i is None:
            raise CorruptImageError(f"F2FS inode {ino} not found on volume {self.volume.id}",
                                    path=self.volume.image.path, where=self.volume.id)
        return i

    def open_key(self, key: dict, stream: str | None = None) -> BinaryIO:
        if stream:
            raise UnsupportedImageError(f"f2fs: no stream named {stream}")
        if key.get("link") is not None:
            data = key["link"].encode("utf-8")
            return ReaderIO(lambda o, n: data[o:o + n], len(data), name=f"f2fs link {key.get('ino')}")
        i = self._inode_for_key(key)
        if i.is_dir:
            return ReaderIO(lambda o, n: b"", 0, name=f"f2fs dir {i.nid}")
        return self._data_reader(i, i.size, f"f2fs inode {i.nid}")

    # ------------------------------------------------------------------ carving support
    def unallocated_ranges(self) -> Iterator[tuple[int, int]]:
        def runs():
            for segno, (_vb, _t, vmap) in enumerate(self.sit_entries()):
                base = self.main_blkaddr + segno * self.bps
                yield from free_runs(vmap, self.bps, msb_first=True, base=base)
        for s, n in merge_runs(runs()):
            yield s * BLK, n * BLK

    def _file_blocks(self, fe: FileEntry) -> list[int]:
        i = self._inode_for_key(fe._key)
        if i.is_dir or i.inline & INLINE_DATA or not i.size:
            return []
        with self.lock:
            bm = self.block_map(i, (i.size + BLK - 1) // BLK)
        return list(bm)

    def entry_slack(self, fe: FileEntry) -> list[tuple[int, int]]:
        if fe.virtual or fe.is_dir or fe._key.get("link") is not None:
            return []
        tail = fe.size % BLK
        if not tail:
            return []
        bm = self._file_blocks(fe)
        if not bm:
            return []
        a = bm[-1]
        if a in (NULL_ADDR, NEW_ADDR, COMPRESS_ADDR) or a >= self.block_count:
            return []
        return [(a * BLK + tail, BLK - tail)]

    def file_data_runs(self, cancel=None) -> Iterator[tuple[int, int]]:
        for n, fe in enumerate(self.walk(include_deleted=False)):
            if cancel is not None and n % 1024 == 0 and cancel():
                return
            if fe.is_dir or fe.virtual or not fe.size or fe.link_target:
                continue
            try:
                bm = self._file_blocks(fe)
            except Exception:  # noqa: BLE001
                continue
            left = fe.size
            runs = []
            for a in bm:
                k = min(left, BLK)
                left -= k
                if a not in (NULL_ADDR, NEW_ADDR, COMPRESS_ADDR) and a < self.block_count:
                    runs.append((a, 1, k))
            cur = None
            for a, _one, k in runs:
                if cur and cur[0] + cur[1] == a * BLK and cur[1] % BLK == 0:
                    cur = (cur[0], cur[1] + k)
                else:
                    if cur:
                        yield cur
                    cur = (a * BLK, k)
            if cur:
                yield cur


def looks_f2fs(b: bytes) -> bool:
    return len(b) >= 1028 and struct.unpack_from("<I", b, SB_OFFSET)[0] == MAGIC
