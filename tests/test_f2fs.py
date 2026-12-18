"""F2FS reader (analyser/image/filesystems/f2fs.py).

Images are built at test time with mkfs.f2fs + sload.f2fs (f2fs-tools; skipped when not installed). Deletion is
simulated at the metadata level the way F2FS records it (dentry bitmap bit cleared, NAT entry zeroed, SIT valid
bit of the inode block cleared) because the kernel driver is not available in the test environment. Pure unit
tests (dentry hash, dentry-slot parsing, CRC) run everywhere.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import struct
import subprocess

import pytest

from analyser.image import open_image
from analyser.image.filesystems import f2fs as F
from analyser.image.volumes import detect_fs

HAVE_TOOLS = bool(shutil.which("mkfs.f2fs") and shutil.which("sload.f2fs"))
needs_tools = pytest.mark.skipif(not HAVE_TOOLS, reason="f2fs-tools (mkfs.f2fs, sload.f2fs) not installed")


# ----------------------------------------------------------------------------- unit tests (no tools needed)

def test_dentry_hash_matches_f2fs_tools():
    # values written by f2fs-tools 1.16 sload (same TEA hash as the kernel)
    assert F.dentry_hash(b"a.txt") == 0xF067D98C
    assert F.dentry_hash(b"dir1") == 0x5C61E318
    assert F.dentry_hash(b"huge.bin") == 0x538C170C
    assert F.dentry_hash(b"long_name_file_with_many_chars_" + b"x" * 40 + b".txt") == 0x69638257
    assert F.dentry_hash(b".") == 0 and F.dentry_hash(b"..") == 0


def test_iter_dentries_live_and_cleared_slots():
    nr = 16
    bitmap = bytearray(2)
    dent = bytearray(nr * F.SIZE_OF_DIR_ENTRY)
    names = bytearray(nr * F.SLOT_LEN)

    def put(slot, ino, name, used):
        struct.pack_into("<IIHB", dent, slot * 11, F.dentry_hash(name), ino, len(name), 1)
        names[slot * 8:slot * 8 + len(name)] = name
        if used:
            for j in range((len(name) + 7) // 8):
                bitmap[(slot + j) >> 3] |= 1 << ((slot + j) & 7)
    put(0, 5, b"kept.txt", True)
    put(1, 6, b"deleted_file.jpg", False)   # 2 slots
    live = list(F.iter_dentries(bytes(bitmap), bytes(dent), bytes(names), nr))
    gone = list(F.iter_dentries(bytes(bitmap), bytes(dent), bytes(names), nr, deleted=True))
    assert [(x[1], x[3]) for x in live] == [(5, b"kept.txt")]
    assert [(x[1], x[3]) for x in gone] == [(6, b"deleted_file.jpg")]
    assert gone[0][4] == F.dentry_hash(b"deleted_file.jpg")


def test_crc_and_detect():
    assert F.f2fs_crc32(b"") == F.MAGIC
    blob = bytearray(4096)
    struct.pack_into("<I", blob, 1024, F.MAGIC)

    class Src:
        size = 4096

        def read_at(self, o, n):
            return bytes(blob[o:o + n])
    assert detect_fs(Src()) == "f2fs"


# ----------------------------------------------------------------------------- image tests

def _tree(root):
    os.makedirs(os.path.join(root, "DCIM", "Camera"))
    os.makedirs(os.path.join(root, "Download"))
    os.makedirs(os.path.join(root, "many"))
    with open(os.path.join(root, "note.txt"), "w") as f:
        f.write("synthetic note\n")
    rnd = bytes((i * 7919 + 13) % 251 for i in range(300_000))
    with open(os.path.join(root, "DCIM", "Camera", "IMG_0001.jpg"), "wb") as f:
        f.write(b"\xff\xd8\xff\xe0" + rnd[:150_000] + b"\xff\xd9")
    with open(os.path.join(root, "Download", "report.pdf"), "wb") as f:
        f.write(b"%PDF-1.4\n" + rnd[:40_001] + b"\n%%EOF\n")
    with open(os.path.join(root, "Download", "big.bin"), "wb") as f:
        f.write(rnd * 7)     # 2.1 MB: direct + direct-node addressing
    for i in range(250):     # forces a non-inline (block) directory
        with open(os.path.join(root, "many", f"file_{i:03}.txt"), "w") as f:
            f.write(f"entry {i}\n")
    os.symlink("note.txt", os.path.join(root, "link"))


def _build(tmp_path, features=None):
    src = tmp_path / "src"
    _tree(str(src))
    img = tmp_path / "userdata.img"
    with open(img, "wb") as f:
        f.truncate(64 << 20)
    cmd = ["mkfs.f2fs", "-q", "-f", "-l", "userdata"]
    if features:
        cmd += ["-O", features]
    subprocess.run(cmd + [str(img)], check=True, capture_output=True)
    subprocess.run(["sload.f2fs", "-f", str(src), str(img)], capture_output=True)   # rc 1 = "fixed" is fine
    return str(src), str(img)


def _fs(img):
    vols = open_image(img).volumes()
    assert vols[0].fs_type == "f2fs"
    return vols[0].open_fs()


@needs_tools
@pytest.mark.parametrize("features", [None, "extra_attr,inode_checksum,sb_checksum,flexible_inline_xattr,"
                                            "inode_crtime,quota,verity"])
def test_live_tree_and_content_match(tmp_path, features):
    src, img = _build(tmp_path, features)
    fs = _fs(img)
    entries = {fe.path: fe for fe in fs.walk()}
    expected = set()
    for dp, dns, fns in os.walk(src):
        for n in dns + fns:
            expected.add("/" + os.path.relpath(os.path.join(dp, n), src).replace(os.sep, "/"))
    assert expected <= set(entries)
    assert not [p for p, fe in entries.items() if fe.deleted]
    for p, fe in entries.items():
        real = os.path.join(src, p.lstrip("/"))
        if os.path.islink(real):
            assert fe.link_target == "note.txt"
            continue
        if fe.is_dir:
            assert os.path.isdir(real)
            continue
        with open(real, "rb") as f:
            want = f.read()
        if features and len(want) > 867 * 4096:
            continue   # sload 1.16 ignores the inline-xattr reserve when writing >867-block files (tool bug)
        got = fe.open().read()
        assert hashlib.sha256(got).hexdigest() == hashlib.sha256(want).hexdigest(), p
    assert entries["/note.txt"].resident        # inline data
    assert entries["/DCIM/Camera/IMG_0001.jpg"].times["modified"]
    if features:
        assert "extra_attr" in fs.info["features"]
        assert fs.inode(fs.root_ino).crtime   # mkfs sets crtime on the root (sload leaves it 0 on files)
    assert fs.info["label"] == "userdata"


@needs_tools
def test_unallocated_and_slack(tmp_path):
    _src, img = _build(tmp_path)
    fs = _fs(img)
    un = list(fs.unallocated_ranges())
    assert un and all(o % 4096 == 0 and n % 4096 == 0 for o, n in un)
    main = fs.main_blkaddr * 4096
    assert all(o >= main for o, _ in un)
    fe = next(f for f in fs.walk() if f.path == "/Download/report.pdf")
    blocks = fs._file_blocks(fe)
    for a in blocks:   # allocated file blocks are never reported as unallocated
        assert not any(o <= a * 4096 < o + n for o, n in un)
    sl = fs.entry_slack(fe)
    assert len(sl) == 1 and sl[0][1] == 4096 - fe.size % 4096
    assert any(p == "/Download/report.pdf" for _o, _n, p in fs.slack_ranges())
    runs = list(fs.file_data_runs())
    assert sum(n for _o, n in runs) >= fe.size


# --- deletion simulation --------------------------------------------------------------------------------

def _patch(img, off, data):
    with open(img, "r+b") as f:
        f.seek(off)
        f.write(data)


def _simulate_delete(img, fs, path):
    """Do what f2fs_unlink + eviction leave on disk: clear the dentry bitmap bit(s) in the parent, zero the NAT
    entry of the inode, clear the SIT valid bit of the inode block. Data blocks are left as they are (freed in
    SIT too)."""
    parent_path, name = path.rsplit("/", 1)
    ents = {fe.path: fe for fe in fs.walk(include_deleted=False)}
    target = ents[path]
    pino = ents[parent_path].ids["inode"] if parent_path else fs.root_ino
    d = fs.inode(pino)
    ino = target.ids["inode"]
    data_blocks = [] if target.resident else [a for a in fs._file_blocks(target) if a]
    inode_blk = fs.inode(ino).blkaddr
    raw_name = name.encode()
    # 1. dentry bitmap
    if d.inline & F.INLINE_DENTRY:
        area = d.inline_area()
        nr = len(area) * 8 // ((11 + 8) * 8 + 1)
        bm = (nr + 7) // 8
        res = len(area) - (19 * nr + bm)
        names_off = bm + res + nr * 11
        for slot in range(nr):
            h, i, nl, _ft = struct.unpack_from("<IIHB", area, bm + res + slot * 11)
            if i == ino and area[names_off + slot * 8:names_off + slot * 8 + nl] == raw_name:
                break
        else:
            raise AssertionError("slot not found")
        area_off = d.blkaddr * 4096 + 360 + d.extra_isize + 4
        bitmap = bytearray(area[:bm])
        for j in range(slot, slot + (len(raw_name) + 7) // 8):
            bitmap[j >> 3] &= ~(1 << (j & 7)) & 0xFF
        _patch(img, area_off, bytes(bitmap))
    else:
        for a in fs.block_map(d, (d.size + 4095) // 4096):
            if not a:
                continue
            b = fs._blk(a)
            for slot in range(F.NR_DENTRY_IN_BLOCK):
                h, i, nl, _ft = struct.unpack_from("<IIHB", b, 30 + slot * 11)
                no = 30 + 214 * 11 + slot * 8
                if i == ino and b[no:no + nl] == raw_name and F._test_bit_le(b[:27], slot):
                    bitmap = bytearray(b[:27])
                    for j in range(slot, slot + (nl + 7) // 8):
                        bitmap[j >> 3] &= ~(1 << (j & 7)) & 0xFF
                    _patch(img, a * 4096, bytes(bitmap))
                    break
            else:
                continue
            break
        else:
            raise AssertionError("slot not found")
    # 2. NAT entry -> block address 0
    assert ino not in fs.nat_journal, "test images from sload keep the NAT journal empty"
    block_off = ino // F.NAT_PER_BLOCK
    addr = fs.nat_blkaddr + (block_off << 1) - (block_off & (fs.bps - 1))
    if F._test_bit_msb(fs.nat_bitmap, block_off):
        addr += fs.bps
    _patch(img, addr * 4096 + (ino % F.NAT_PER_BLOCK) * 9 + 5, b"\0\0\0\0")
    # 3. SIT: clear the valid bits of the inode block and the data blocks
    sit_blocks = (fs.seg_sit >> 1) << fs.log_bps
    for blk in [inode_blk, *data_blocks]:
        rel = blk - fs.main_blkaddr
        segno, off = rel >> fs.log_bps, rel & (fs.bps - 1)
        assert segno not in fs.sit_journal
        so = segno // F.SIT_PER_BLOCK
        sa = fs.sit_blkaddr + so + (sit_blocks if F._test_bit_msb(fs.sit_bitmap, so) else 0)
        eo = sa * 4096 + (segno % F.SIT_PER_BLOCK) * 74
        with open(img, "rb") as f:
            f.seek(eo)
            ent = bytearray(f.read(74))
        vb = struct.unpack_from("<H", ent, 0)[0]
        ent[2 + (off >> 3)] &= ~(0x80 >> (off & 7)) & 0xFF
        struct.pack_into("<H", ent, 0, (vb & ~0x3FF) | max(0, (vb & 0x3FF) - 1))
        _patch(img, eo, bytes(ent))
    return ino, data_blocks


@needs_tools
def test_deleted_file_recovered_in_original_folder(tmp_path):
    src, img = _build(tmp_path)
    fs = _fs(img)
    ino, blocks = _simulate_delete(img, fs, "/DCIM/Camera/IMG_0001.jpg")
    ino2, _ = _simulate_delete(img, _fs_fresh(img), "/many/file_042.txt")
    fs = _fs_fresh(img)
    ents = {fe.path: fe for fe in fs.walk()}
    fe = ents["/DCIM/Camera/IMG_0001.jpg"]
    assert fe.deleted and not fe.allocated and not fe.orphan
    assert fe.ids["inode"] == ino
    assert "cleared directory-entry slot" in fe.note and "currently unallocated" in fe.note
    with open(os.path.join(src, "DCIM", "Camera", "IMG_0001.jpg"), "rb") as f:
        assert fe.open().read() == f.read()
    fe2 = ents["/many/file_042.txt"]
    assert fe2.deleted and fe2.open().read() == b"entry 42\n"
    assert fe2.ids["inode"] == ino2
    # the live listing no longer contains them
    live = {f.path for f in fs.walk(include_deleted=False)}
    assert "/DCIM/Camera/IMG_0001.jpg" not in live and "/many/file_042.txt" not in live
    # their blocks are now unallocated space (carving input)
    un = list(fs.unallocated_ranges())
    assert all(any(o <= b * 4096 < o + n for o, n in un) for b in blocks)
    # deterministic
    assert [f.path for f in _fs_fresh(img).walk()] == [f.path for f in _fs_fresh(img).walk()]


def _fs_fresh(img):
    from analyser.image import close_cached
    close_cached()
    return F.F2fsFileSystem(open_image(img).volumes()[0])
