"""Regression tests for failures found by running the public DFTT reference images (docs/validation/
reference-datasets.md). Synthetic images only: the DFTT images themselves are GPL test data and are not committed.

* DFTT #1: logical volumes reached through the 3rd entry of an EBR, and through a second EBR (link entries are
  relative to the extended partition start, data entries relative to the EBR holding them).
* DFTT #2 / #4: short strings and strings with digits inside unidentified binary files must be indexed.
* DFTT #2: a deleted long-file-name slot whose attribute byte was cleared must not be listed as a garbled file.
"""
from __future__ import annotations

import random
import struct

from analyser.extract.formats.common import all_strings
from analyser.image import open_image
from analyser.image.volumes import parse_mbr

SEC = 512


# ------------------------------------------------------------------ helpers
class _Src:
    def __init__(self, data: bytes):
        self.data = data

    def read_at(self, off: int, n: int) -> bytes:
        return self.data[off:off + n]


def _pt_entry(ptype: int, lba: int, count: int, status: int = 0) -> bytes:
    return bytes([status, 0, 0, 0, ptype, 0, 0, 0]) + struct.pack("<II", lba, count)


def _table(entries: list[bytes]) -> bytes:
    b = bytearray(SEC)
    for i, e in enumerate(entries):
        b[446 + 16 * i: 462 + 16 * i] = e
    b[510:512] = b"\x55\xaa"
    return bytes(b)


def _fat16_boot(total_sectors: int, label: bytes = b"NO NAME    ") -> bytes:
    b = bytearray(SEC)
    b[0:3] = b"\xeb\x3c\x90"
    b[3:11] = b"MSDOS5.0"
    struct.pack_into("<HBHBHHBHHHII", b, 11, SEC, 1, 1, 2, 512, total_sectors if total_sectors < 65536 else 0,
                     0xF8, 32, 63, 255, 0, total_sectors if total_sectors >= 65536 else 0)
    b[36] = 0x80
    b[38] = 0x29
    b[43:54] = label
    b[54:62] = b"FAT16   "
    b[510:512] = b"\x55\xaa"
    return bytes(b)


def _dirent(name83: bytes, attr: int, cluster: int, size: int) -> bytes:
    e = bytearray(32)
    e[0:11] = name83
    e[11] = attr
    struct.pack_into("<H", e, 26, cluster)
    struct.pack_into("<I", e, 28, size)
    return bytes(e)


def _lfn_slot(seq: int, name: str, csum: int, attr: int = 0x0F) -> bytes:
    u = (name.encode("utf-16-le") + b"\x00\x00").ljust(26, b"\xff")[:26]
    e = bytearray(32)
    e[0] = seq
    e[1:11] = u[0:10]
    e[11] = attr
    e[12] = 0
    e[13] = csum
    e[14:26] = u[10:22]
    e[26:28] = b"\x00\x00"
    e[28:32] = u[22:26]
    return bytes(e)


def _csum(sn: bytes) -> int:
    c = 0
    for ch in sn:
        c = (((c & 1) << 7) + (c >> 1) + ch) & 0xFF
    return c


# ------------------------------------------------------------------ DFTT #1: EBR chain
def test_ebr_third_entry_and_second_ebr_are_found():
    disk = bytearray(400 * SEC)
    ext = 100
    disk[0:SEC] = _table([_pt_entry(0x04, 1, 50), _pt_entry(0x05, ext, 300)])
    # EBR #1 (at the extended start): two data entries relative to this EBR + a link relative to the extended start
    disk[ext * SEC:(ext + 1) * SEC] = _table([_pt_entry(0x04, 1, 40), _pt_entry(0x04, 50, 40),
                                              _pt_entry(0x05, 150, 100)])
    # EBR #2 at ext+150: one data entry relative to EBR #2, plus a link back to EBR #1 (loop must be ignored)
    disk[(ext + 150) * SEC:(ext + 151) * SEC] = _table([_pt_entry(0x06, 1, 60), _pt_entry(0x05, 0 + 0, 0),
                                                        _pt_entry(0x0F, 150, 100)])
    parts = parse_mbr(_Src(bytes(disk)))
    starts = sorted(p.offset // SEC for p in parts)
    assert starts == [1, ext + 1, ext + 50, ext + 151]
    logical = [p for p in parts if p.extra.get("logical")]
    assert [p.index for p in logical] == [5, 6, 7]
    assert {p.extra["mbr_type"] for p in logical} == {0x04, 0x06}


def test_ebr_self_loop_terminates():
    disk = bytearray(200 * SEC)
    disk[0:SEC] = _table([_pt_entry(0x05, 10, 150)])
    disk[10 * SEC:11 * SEC] = _table([_pt_entry(0x04, 1, 20), _pt_entry(0x05, 0, 150)])   # link to itself (rel 0)
    parts = parse_mbr(_Src(bytes(disk)))
    assert [p.offset // SEC for p in parts] == [11]


def test_ordinary_two_entry_chain_unchanged():
    disk = bytearray(300 * SEC)
    disk[0:SEC] = _table([_pt_entry(0x07, 1, 40), _pt_entry(0x0F, 50, 200)])
    disk[50 * SEC:51 * SEC] = _table([_pt_entry(0x07, 63, 30), _pt_entry(0x05, 100, 80)])
    disk[150 * SEC:151 * SEC] = _table([_pt_entry(0x83, 63, 30)])
    parts = parse_mbr(_Src(bytes(disk)))
    assert [(p.index, p.offset // SEC) for p in parts] == [(1, 1), (5, 113), (6, 213)]


# ------------------------------------------------------------------ DFTT #2/#4: strings of unidentified binaries
def test_all_strings_keeps_short_and_digit_strings_unfiltered():
    rnd = random.Random(3)
    blob = (b"\x00" * 100 + b"first" + b"\x00" * 50 + b"\xd0\xb2" + b"1fragment1" + b"\xad" + rnd.randbytes(300)
            + b"\xea" + b"a?b\\c*d$e#f[g^" + b"\xda" + "wide1".encode("utf-16-le") + b"\xff\xfe")
    s = all_strings(blob)
    lines = s.split("\n")
    for want in ("first", "1fragment1", "a?b\\c*d$e#f[g^", "wide1"):
        assert want in lines, want
    assert all_strings(blob) == s                                  # deterministic
    assert len(all_strings(rnd.randbytes(100_000), limit=1000)) <= 1000


def test_unknown_binary_file_text_is_fully_indexed():
    from analyser.extract.analyse import analyse
    from analyser.extract.model import AnalyseOptions
    from analyser.extract.sniff import sniff
    import io
    rnd = random.Random(5)
    data = rnd.randbytes(700) + b"\x01first\x02" + rnd.randbytes(200) + b"\x002fragment sentence2\x00" + rnd.randbytes(50)
    ti = sniff(data[:4096], "file1.dat")
    assert ti.category == "Unknown"
    a = analyse(lambda: io.BytesIO(data), "file1.dat", len(data), ti, AnalyseOptions())
    assert "first" in a.text.split("\n") and "2fragment sentence2" in a.text
    from analyser.extract.keywords import Matcher
    hits = {k for k, _n, _s in Matcher([{"id": 1, "term": "first", "case_sensitive": True},
                                        {"id": 2, "term": "2fragment sentence2", "case_sensitive": True},
                                        {"id": 3, "term": "FirST"}]).scan(a.text)}
    assert hits == {1, 2, 3}


# ------------------------------------------------------------------ DFTT #2: deleted LFN with cleared attribute
def _fat_image(tmp_path, root_entries: list[bytes], files: dict[int, bytes]) -> str:
    total = 4200   # FAT16 needs >= 4085 clusters
    img = bytearray(total * SEC)
    img[0:SEC] = _fat16_boot(total)
    fat_off = SEC
    fat = bytearray(32 * SEC)
    struct.pack_into("<HH", fat, 0, 0xFFF8, 0xFFFF)
    for c in files:
        struct.pack_into("<H", fat, 2 * c, 0xFFFF)
    img[fat_off:fat_off + len(fat)] = fat
    img[fat_off + len(fat):fat_off + 2 * len(fat)] = fat
    root_off = SEC + 2 * len(fat)
    root = b"".join(root_entries)
    img[root_off:root_off + len(root)] = root
    heap = root_off + 512 * 32
    for c, data in files.items():
        img[heap + (c - 2) * SEC: heap + (c - 2) * SEC + len(data)] = data
    p = tmp_path / "fat16.dd"
    p.write_bytes(bytes(img))
    return str(p)


def test_deleted_lfn_with_cleared_attribute_is_not_garbled(tmp_path):
    sn_live = b"FILE1   DAT"
    sn_del = b"FILE5   DAT"
    entries = [
        _lfn_slot(0x41, "file1.dat", _csum(sn_live)), _dirent(sn_live, 0x20, 2, 5),
        # deleted: LFN slot's sequence byte -> 0xE5 and (as in DFTT #2) its attribute byte cleared to 0x00
        _lfn_slot(0xE5, "file5.dat", _csum(sn_del), attr=0x00), _dirent(b"\xe5" + sn_del[1:], 0x20, 3, 7),
        # deleted LFN whose checksum does not belong to the 8.3 entry after it -> keep the 8.3 name with '_'
        _lfn_slot(0xE5, "other.txt", 0x12), _dirent(b"\xe5" + b"ILE6   DAT", 0x20, 4, 3),
    ]
    path = _fat_image(tmp_path, entries, {2: b"hello", 3: b"deleted", 4: b"abc"})
    with open_image(path) as img:
        vols = img.volumes()
        assert vols and vols[0].fs_type == "fat"
        ents = list(vols[0].open_fs().walk())
    names = sorted(e.name for e in ents if not e.virtual)
    assert all(ch.isprintable() for n in names for ch in n), names
    assert "file1.dat" in names and "file5.dat" in names and "_ILE6.DAT" in names
    assert len([n for n in names if "\x00" in n or n.startswith("_f")]) == 0
    e5 = next(e for e in ents if e.name == "file5.dat")
    assert e5.deleted and e5.extra["short_name"] == "_ILE5.DAT"
