"""FAT12/16/32 and exFAT - own read-only parser (libfsfat does not expose deleted directory entries).

* Allocated entries: names (LFN / exFAT name entries, 8.3 with NT lower-case flags), times, cluster chains.
* Deleted entries (FAT: first byte 0xE5; exFAT: in-use bit cleared) are listed in place with ``deleted=True``.
  Their content is recovered best effort: FAT zeroes the chain on delete, so data is read from the first
  cluster assuming contiguous allocation (``note`` says so, and whether those clusters are now reallocated).
  The first character of a deleted 8.3 name is lost and shown as '_' unless the long name is intact.
* FAT times are local time of the recording system (no zone) and are returned as if UTC; exFAT times apply
  the recorded UTC offset when present. ``extra['times_local']`` flags this.
"""
from __future__ import annotations

import calendar
import struct
from collections import OrderedDict
from typing import BinaryIO, Iterator

from .._io import ReaderIO
from ..errors import CorruptImageError, ImageReadError
from . import FileEntry, FileSystem, empty_times, free_runs, merge_runs

ATTR_RO, ATTR_HIDDEN, ATTR_SYSTEM, ATTR_LABEL, ATTR_DIR, ATTR_ARCHIVE = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20
ATTR_LFN = 0x0F
MAX_DIR_BYTES = 64 * 1024 * 1024


def _dos_time(date: int, time: int, tenth: int = 0) -> float | None:
    if date == 0:
        return None
    y, mo, d = 1980 + (date >> 9), (date >> 5) & 0x0F, date & 0x1F
    h, mi, s = time >> 11, (time >> 5) & 0x3F, (time & 0x1F) * 2
    if not (1 <= mo <= 12 and 1 <= d <= 31 and h < 24 and mi < 60 and s < 60):
        return None
    try:
        return calendar.timegm((y, mo, d, h, mi, s, 0, 0, 0)) + tenth / 100.0
    except (ValueError, OverflowError):
        return None


def _lfn_checksum(sn: bytes) -> int:
    csum = 0
    for ch in sn:
        csum = (((csum & 1) << 7) + (csum >> 1) + ch) & 0xFF
    return csum


def _alias_first(lfn: str) -> list[int]:
    """Candidate first bytes of the 8.3 alias Windows/Linux generate for this long name."""
    t = lfn.lstrip(". ")
    out = []
    if t:
        c = t[0].upper()
        if c.isascii() and c.isprintable():
            out.append(ord(c) if c not in "+,;=[] " else ord("_"))
        else:
            out.append(ord("_"))
            try:
                out.append(c.encode("cp437")[0])
            except (UnicodeEncodeError, IndexError):
                pass
    return out


def _deleted_lfn_shaped(e: bytes) -> bool:
    """A deleted directory slot that is an LFN fragment even though its attribute byte is not 0x0F: no first cluster,
    type byte 0, and UTF-16LE name characters (high bytes 0 / padding 0xFFFF) - an 8.3 name cannot contain NUL."""
    if e[26] or e[27] or e[12]:
        return False
    chars = bytes(e[1:11] + e[14:26] + e[28:32])
    if len(chars) != 26:
        return False
    units = [chars[i:i + 2] for i in range(0, 26, 2)]
    seen_end = False
    n_text = 0
    for u in units:
        if seen_end:
            if u not in (b"\xff\xff", b"\x00\x00"):
                return False
        elif u == b"\x00\x00":
            seen_end = True
        elif u[1] == 0 and 0x20 <= u[0] < 0x7f:
            n_text += 1
        elif u == b"\xff\xff":
            seen_end = True
        else:
            return False
    return n_text >= 1 and e[2] == 0


def open_fat(volume):
    b = volume.source.read_at(0, 512)
    if b[3:11] == b"EXFAT   ":
        return ExFatFileSystem(volume)
    return FatFileSystem(volume)


class _FatBase(FileSystem):
    """Shared cluster / FAT access for FAT and exFAT."""

    fat_bits = 32
    eoc = 0x0FFFFFF8
    bad = 0x0FFFFFF7

    def _setup_cache(self):
        self._fat_cache: OrderedDict = OrderedDict()

    def read(self, off: int, n: int) -> bytes:
        data = self.volume.source.read_at(off, n)
        if len(data) != n:
            raise ImageReadError(f"{self.fs_type} structure at volume offset {off} lies beyond the end of volume "
                                 f"{self.volume.id} (truncated image?)", path=self.volume.image.path, offset=off,
                                 length=n, where=self.volume.id)
        return data

    def _fat_block(self, bi: int) -> bytes:
        blk = self._fat_cache.get(bi)
        if blk is None:
            blk = self.volume.source.read_at(self.fat_offset + bi * 65536, 65536)
            self._fat_cache[bi] = blk
            if len(self._fat_cache) > 64:
                self._fat_cache.popitem(last=False)
        return blk

    def _fat_bytes(self, off: int, n: int) -> bytes:
        bi, bo = divmod(off, 65536)
        blk = self._fat_block(bi)
        if bo + n <= len(blk):
            return blk[bo:bo + n]
        return (blk[bo:] + self._fat_block(bi + 1))[:n]

    def fat_entry(self, c: int) -> int:
        if self.fat_bits == 12:
            raw = self._fat_bytes(c + c // 2, 2)
            if len(raw) < 2:
                return 0
            v = struct.unpack("<H", raw)[0]
            return v >> 4 if c & 1 else v & 0x0FFF
        if self.fat_bits == 16:
            raw = self._fat_bytes(c * 2, 2)
            return struct.unpack("<H", raw)[0] if len(raw) == 2 else 0
        raw = self._fat_bytes(c * 4, 4)
        v = struct.unpack("<I", raw)[0] if len(raw) == 4 else 0
        return v & 0x0FFFFFFF if self.fs_type == "fat" else v

    def chain(self, first: int, max_clusters: int | None = None) -> list[tuple[int, int]]:
        """Cluster runs [(start, count)] following the FAT. Stops at EOC / free / bad / loop."""
        runs: list[tuple[int, int]] = []
        c = first
        seen = 0
        limit = max_clusters if max_clusters is not None else self.cluster_count + 2
        while 2 <= c < self.cluster_count + 2 and seen < limit:
            if runs and runs[-1][0] + runs[-1][1] == c:
                runs[-1] = (runs[-1][0], runs[-1][1] + 1)
            else:
                runs.append((c, 1))
            seen += 1
            nxt = self.fat_entry(c)
            if nxt >= self.eoc or nxt == self.bad or nxt < 2:
                break
            c = nxt
        return runs

    def cluster_offset(self, c: int) -> int:
        return self.heap_offset + (c - 2) * self.cluster_size

    def runs_reader(self, runs: list[tuple[int, int]], size: int, label: str):
        cs = self.cluster_size
        # cumulative byte starts of runs
        starts = []
        acc = 0
        for s, n in runs:
            starts.append(acc)
            acc += n * cs
        avail = acc

        def read_at(off: int, n: int) -> bytes:
            out = []
            end = min(off + n, size)
            if end > avail:
                raise ImageReadError(f"{label}: cluster chain is shorter ({avail} bytes) than the file size ({size}); "
                                     f"bytes {avail}-{size} cannot be read", path=self.volume.image.path,
                                     offset=avail, length=size - avail, where=label)
            pos = off
            i = 0
            # find first run
            lo, hi = 0, len(starts) - 1
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if starts[mid] <= pos:
                    lo = mid
                else:
                    hi = mid - 1
            i = lo
            while pos < end and i < len(runs):
                rs, rn = runs[i]
                in_run = pos - starts[i]
                k = min(end - pos, rn * cs - in_run)
                if k <= 0:
                    i += 1
                    continue
                with self.lock:
                    out.append(self.read(self.cluster_offset(rs) + in_run, k))
                pos += k
                i += 1
            return b"".join(out)
        return read_at

    def open_key(self, key: dict, stream: str | None = None) -> BinaryIO:
        if stream:
            raise CorruptImageError(f"{self.fs_type} has no named streams")
        size = 0 if key.get("d") else key["s"]
        first = key["c"]
        if size == 0 or first < 2:
            return ReaderIO(lambda o, n: b"", 0)
        nclus = -(-size // self.cluster_size)
        if key.get("del") or key.get("nfc"):
            runs = [(first, nclus)]  # deleted: contiguous assumption; exFAT NoFatChain: contiguous by definition
        else:
            with self.lock:
                runs = self.chain(first, nclus)
        label = f"{self.fs_type} cluster {first}"
        return ReaderIO(self.runs_reader(runs, size, label), size, name=label)

    def _note_deleted(self, first: int, size: int, is_dir: bool) -> str:
        if is_dir:
            return "deleted folder: entries recovered from its first cluster (best effort)"
        if size == 0 or first < 2:
            return "deleted: no data clusters recorded"
        reused = False
        try:
            with self.lock:
                reused = self._cluster_in_use(first)
        except ImageReadError:
            pass
        msg = "deleted: content recovered assuming contiguous clusters from the first cluster"
        if reused:
            msg += "; the first cluster is now allocated to another file (content likely overwritten)"
        return msg

    # ------------------------------------------------------------------ slack (carving engine)
    def _file_runs(self, fe: FileEntry) -> list[tuple[int, int]]:
        """Cluster runs [(first cluster, count)] holding an allocated file's data (exactly ceil(size / cs))."""
        key = fe._key
        size, first = key.get("s") or 0, key.get("c") or 0
        if key.get("d") or key.get("del") or size <= 0 or first < 2:
            return []
        nclus = -(-size // self.cluster_size)
        if key.get("nfc"):
            return [(first, nclus)]
        with self.lock:
            runs = self.chain(first, nclus)
        if sum(n for _, n in runs) < nclus:
            return []                     # broken chain: the slack position is unknown
        return runs

    def entry_slack(self, fe: FileEntry) -> list[tuple[int, int]]:
        cs = self.cluster_size
        tail = (fe._key.get("s") or 0) % cs
        if not tail:
            return []
        runs = self._file_runs(fe)
        if not runs:
            return []
        last = runs[-1][0] + runs[-1][1] - 1
        return [(self.cluster_offset(last) + tail, cs - tail)]

    def file_data_runs(self, cancel=None) -> Iterator[tuple[int, int]]:
        cs = self.cluster_size
        for i, fe in enumerate(self.walk(include_deleted=False)):
            if cancel is not None and i % 1024 == 0 and cancel():
                return
            if fe.is_dir or fe.virtual or not fe.size:
                continue
            try:
                runs = self._file_runs(fe)
            except Exception:  # noqa: BLE001
                continue
            left = fe._key.get("s") or 0
            for c, n in runs:
                k = min(left, n * cs)
                if k > 0:
                    yield self.cluster_offset(c), k
                left -= k

    def unallocated_ranges(self) -> Iterator[tuple[int, int]]:
        cs = self.cluster_size
        for s, n in merge_runs(self._free_cluster_runs()):
            yield self.cluster_offset(s), n * cs


class FatFileSystem(_FatBase):
    fs_type = "fat"

    def __init__(self, volume):
        super().__init__(volume)
        self._setup_cache()
        b = volume.source.read_at(0, 512)
        if len(b) < 512:
            raise CorruptImageError(f"FAT boot sector of volume {volume.id} is truncated", path=volume.image.path)
        bps, spc, reserved, nfats, root_entries, total16, _media, fatsz16 = struct.unpack_from("<HBHBHHBH", b, 11)
        total32, fatsz32, = struct.unpack_from("<II", b, 32)
        if not bps or not spc or not nfats:
            raise CorruptImageError(f"FAT boot sector of volume {volume.id} is invalid", path=volume.image.path)
        fatsz = fatsz16 or fatsz32
        total = total16 or total32
        root_dir_sectors = (root_entries * 32 + bps - 1) // bps
        data_sec = total - (reserved + nfats * fatsz + root_dir_sectors)
        self.cluster_count = max(0, data_sec // spc)
        self.fat_bits = 12 if self.cluster_count < 4085 else 16 if self.cluster_count < 65525 else 32
        if fatsz16 == 0 and root_entries == 0:
            self.fat_bits = 32
        self.eoc = {12: 0xFF8, 16: 0xFFF8, 32: 0x0FFFFFF8}[self.fat_bits]
        self.bad = self.eoc - 1
        self.bps, self.cluster_size = bps, bps * spc
        self.fat_offset = reserved * bps
        self.root_offset = (reserved + nfats * fatsz) * bps
        self.root_size = root_entries * 32
        self.heap_offset = self.root_offset + root_dir_sectors * bps
        self.root_cluster = struct.unpack_from("<I", b, 44)[0] if self.fat_bits == 32 else 0
        lab_off = 71 if self.fat_bits == 32 else 43
        self.info = {"fat_type": f"FAT{self.fat_bits}", "cluster_size": self.cluster_size,
                     "clusters": self.cluster_count, "oem": b[3:11].decode("latin-1").strip(),
                     "serial_number": f"{struct.unpack_from('<I', b, lab_off - 4)[0]:08X}",
                     "boot_label": b[lab_off:lab_off + 11].decode("latin-1").strip(),
                     "times": "local time of the recording system (stored without zone)"}

    def _cluster_in_use(self, c: int) -> bool:
        return self.fat_entry(c) != 0

    def _free_cluster_runs(self):
        for c in range(2, self.cluster_count + 2):
            if self.fat_entry(c) == 0:
                yield c, 1

    # ------------------------------------------------------------------ directories
    def _dir_bytes(self, first: int, deleted: bool) -> bytes:
        if first == 0 and self.fat_bits != 32:
            return self.read(self.root_offset, self.root_size)
        if first == 0:
            first = self.root_cluster
        if deleted:
            runs = [(first, 1)]
        else:
            runs = self.chain(first, MAX_DIR_BYTES // self.cluster_size)
        out = bytearray()
        for s, n in runs:
            out += self.read(self.cluster_offset(s), n * self.cluster_size)
        return bytes(out)

    def _dir_runs(self, first: int, deleted: bool):
        if first == 0 and self.fat_bits != 32:
            return None
        if first == 0:
            first = self.root_cluster
        return [(first, 1)] if deleted else self.chain(first, MAX_DIR_BYTES // self.cluster_size)

    def _dir_pos_to_offset(self, runs, pos: int) -> int:
        """Volume byte offset of directory byte ``pos`` (stable id of the directory entry)."""
        if runs is None:
            return self.root_offset + pos
        k = pos
        for s, n in runs:
            if k < n * self.cluster_size:
                return self.cluster_offset(s) + k
            k -= n * self.cluster_size
        return -1

    def _parse_dir(self, data: bytes, deleted_dir: bool):
        """Yield (name, short_name, raw_entry, pos, deleted)."""
        lfn_parts: list[tuple[int, str, int]] = []
        for pos in range(0, len(data) - 31, 32):
            e = data[pos:pos + 32]
            first = e[0]
            if first == 0x00:
                break
            attr = e[11]
            is_del = first == 0xE5
            if is_del and attr != ATTR_LFN and _deleted_lfn_shaped(e):
                attr = ATTR_LFN     # deleted LFN slot whose attribute byte was also cleared (seen in DFTT #2)
            if attr == ATTR_LFN and not (e[26] or e[27]):
                chars = e[1:11] + e[14:26] + e[28:32]
                part = chars.decode("utf-16-le", "replace")
                part = part.split("\0")[0]
                lfn_parts.append((first, part, e[13]))
                continue
            if attr & ATTR_LABEL and not attr & ATTR_DIR:
                lfn_parts = []
                lab = e[0:11].decode("latin-1").strip()
                if not is_del:
                    self.info.setdefault("volume_label", lab)
                    labs = self.info.setdefault("volume_label_entries", [])
                    if len(labs) < 50:
                        labs.append(lab)
                # anomaly: a volume-label entry that records data clusters / a size is listed as an entry so the
                # data hidden there is examined (recovery-parity; DFTT #9)
                lc = struct.unpack_from("<H", e, 26)[0] | (struct.unpack_from("<H", e, 20)[0] << 16
                                                            if self.fat_bits == 32 else 0)
                if is_del or not (lc or struct.unpack_from("<I", e, 28)[0]):
                    continue
                self.info["label_entries_with_data"] = self.info.get("label_entries_with_data", 0) + 1
            raw_name = bytes(e[0:11])
            if raw_name[0] == 0x05:
                raw_name = b"\xe5" + raw_name[1:]
            if is_del:
                raw_name = b"_" + raw_name[1:]
            base = raw_name[0:8].decode("cp437", "replace").rstrip()
            ext = raw_name[8:11].decode("cp437", "replace").rstrip()
            if e[12] & 0x08:
                base = base.lower()
            if e[12] & 0x10:
                ext = ext.lower()
            short = f"{base}.{ext}" if ext else base
            name = short
            if lfn_parts:
                parts = list(reversed(lfn_parts))
                lfn = "".join(p[1] for p in parts).rstrip("\uffff")
                ok = all(p[2] == parts[0][2] for p in parts)
                if ok and not is_del:
                    ok = parts[0][2] == _lfn_checksum(bytes(e[0:11]))
                elif ok:
                    # deleted: the 8.3 first byte is lost (0xE5); the checksum must match with the first character
                    # the 8.3 alias would have had (upper-cased first LFN character), else the LFN slots may belong
                    # to another deleted file -> keep the 8.3 name with the '_' marker
                    ok = any(parts[0][2] == _lfn_checksum(bytes([c]) + bytes(e[1:11])) for c in _alias_first(lfn))
                if ok and lfn and all(ch.isprintable() for ch in lfn):
                    name = lfn
                lfn_parts = []
            if short in (".", ".."):
                continue
            if any(c < 0x20 and c != 0x05 for c in e[0:11]):
                continue    # not a valid 8.3 entry (allocated or deleted): never list it with a garbled name
            yield name, short, e, pos, is_del

    def walk(self, include_deleted: bool = True) -> Iterator[FileEntry]:
        stack = [(0, "/", False, 0, {0})]
        while stack:
            first, dpath, dir_deleted, parent_first, anc = stack.pop()
            try:
                with self.lock:
                    data = self._dir_bytes(first, dir_deleted)
            except ImageReadError as ex:
                name = "[unreadable directory]"
                yield FileEntry(self, {"virtual": True}, self.join(dpath, name), name, is_dir=False, size=0,
                                virtual=True, note=str(ex))
                continue
            with self.lock:
                druns = self._dir_runs(first, dir_deleted)
            names_seen: set[str] = set()
            subdirs = []
            for name, short, e, pos, is_del in self._parse_dir(data, dir_deleted):
                if is_del and not include_deleted:
                    continue
                attr = e[11]
                hi, = struct.unpack_from("<H", e, 20)
                lo, = struct.unpack_from("<H", e, 26)
                c = lo | ((hi << 16) if self.fat_bits == 32 else 0)
                size, = struct.unpack_from("<I", e, 28)
                is_dir = bool(attr & ATTR_DIR)
                deleted = is_del or dir_deleted
                path = self.join(dpath, name)
                if path in names_seen or (deleted and name in names_seen):
                    path = f"{path} (deleted #{pos})" if deleted else f"{path} (#{pos})"
                names_seen.add(path)
                times = empty_times()
                ct, cd, ad, _hi, wt, wd = struct.unpack_from("<HHHHHH", e, 14)
                times["created"] = _dos_time(cd, ct, e[13])
                times["modified"] = _dos_time(wd, wt)
                times["accessed"] = _dos_time(ad, 0)
                dent_off = self._dir_pos_to_offset(druns, pos)
                note = None
                if deleted:
                    with self.lock:
                        note = self._note_deleted(c, size, is_dir)
                if attr & ATTR_LABEL and not is_dir:
                    note = ((note + "; ") if note else "") + (
                        "file-system anomaly: volume-label directory entry that records data clusters and a size "
                        "(data hidden in a volume-label entry)")
                fe = FileEntry(self, {"c": c, "s": size, "d": is_dir, "del": deleted, "de": dent_off}, path, name,
                               is_dir=is_dir, size=0 if is_dir else size, allocated=not deleted, deleted=deleted,
                               times=times, ids={"mft_entry": None, "mft_sequence": None, "inode": None,
                                                 "parent_ref": parent_first, "first_cluster": c,
                                                 "dir_entry_offset": dent_off},
                               attributes=attr, note=note,
                               extra={"short_name": short, "times_local": True})
                yield fe
                if is_dir and c >= 2 and c not in anc and (include_deleted or not deleted):
                    subdirs.append((c, path, deleted, first, anc | {c}))
            for sd in reversed(subdirs):
                stack.append(sd)


class ExFatFileSystem(_FatBase):
    fs_type = "exfat"

    def __init__(self, volume):
        super().__init__(volume)
        self._setup_cache()
        b = volume.source.read_at(0, 512)
        if len(b) < 512:
            raise CorruptImageError(f"exFAT boot sector of volume {volume.id} is truncated", path=volume.image.path)
        fat_off, fat_len, heap_off, ccount, root = struct.unpack_from("<IIIII", b, 80)
        serial, = struct.unpack_from("<I", b, 100)
        bps = 1 << b[108]
        spc = 1 << b[109]
        self.bps, self.cluster_size = bps, bps * spc
        self.fat_offset = fat_off * bps
        self.heap_offset = heap_off * bps
        self.cluster_count = ccount
        self.root_cluster = root
        self.fat_bits = 32
        self.eoc = 0xFFFFFFF8
        self.bad = 0xFFFFFFF7
        self.bitmap = None  # (first cluster, length)
        self.info = {"fat_type": "exFAT", "cluster_size": self.cluster_size, "clusters": ccount,
                     "serial_number": f"{serial:08X}"}
        with self.lock:
            for *_x, e, _pos, _del in self._entries(self._read_chain(root)):
                pass  # first pass over root picks up bitmap + label

    def _read_chain(self, first: int, nfc: bool = False, size: int | None = None) -> bytes:
        if nfc and size is not None:
            runs = [(first, -(-size // self.cluster_size))]
        else:
            runs = self.chain(first, MAX_DIR_BYTES // self.cluster_size)
        out = bytearray()
        for s, n in runs:
            out += self.read(self.cluster_offset(s), n * self.cluster_size)
        return bytes(out)

    def _entries(self, data: bytes):
        """Yield (set entries list, primary pos, deleted) for each file entry set; handles bitmap/label."""
        i = 0
        n = len(data) // 32
        while i < n:
            e = data[i * 32:(i + 1) * 32]
            t = e[0]
            if t == 0x00:
                break
            if t == 0x81 and self.bitmap is None:
                self.bitmap = struct.unpack_from("<IQ", e, 20)
            elif t == 0x83:
                cnt = e[1]
                self.info["volume_label"] = e[2:2 + 2 * min(cnt, 11)].decode("utf-16-le", "replace")
            if t & 0x7F == 0x05 and t in (0x85, 0x05):
                sec = e[1]
                group = [data[(i + k) * 32:(i + k + 1) * 32] for k in range(sec + 1) if i + k < n]
                deleted = t == 0x05
                if len(group) >= 2 and group[1][0] & 0x7F == 0x40:
                    yield group, i * 32, deleted
                    i += len(group)
                    continue
            i += 1

    @staticmethod
    def _ts(v: int, ms10: int, utc: int) -> float | None:
        t = _dos_time(v >> 16, v & 0xFFFF, ms10)
        if t is None:
            return None
        if utc & 0x80:
            off = utc & 0x7F
            if off & 0x40:
                off -= 0x80
            t -= off * 15 * 60
        return t

    def _cluster_in_use(self, c: int) -> bool:
        if not self.bitmap:
            return False
        first, _ln = self.bitmap
        bi = (c - 2) // 8
        byte = self.read(self.cluster_offset(first) + bi, 1)[0]
        return bool(byte >> ((c - 2) % 8) & 1)

    def _free_cluster_runs(self):
        if not self.bitmap:
            return
        first, ln = self.bitmap
        data = self._read_chain(first, True, ln)
        yield from free_runs(data, self.cluster_count, base=2)

    def walk(self, include_deleted: bool = True) -> Iterator[FileEntry]:
        stack = [(self.root_cluster, "/", False, False, None, 0, {self.root_cluster})]
        while stack:
            first, dpath, nfc, dir_deleted, dsize, parent_first, anc = stack.pop()
            try:
                with self.lock:
                    data = self._read_chain(first, nfc or dir_deleted, dsize if (nfc or dir_deleted) else None)
            except ImageReadError as ex:
                name = "[unreadable directory]"
                yield FileEntry(self, {"virtual": True}, self.join(dpath, name), name, is_dir=False, size=0,
                                virtual=True, note=str(ex))
                continue
            seen: set[str] = set()
            subdirs = []
            for group, pos, is_del in self._entries(data):
                if is_del and not include_deleted:
                    continue
                p, st = group[0], group[1]
                attr, = struct.unpack_from("<H", p, 4)
                cts, mts, ats = struct.unpack_from("<III", p, 8)
                c10, m10, cu, mu, au = p[20], p[21], p[22], p[23], p[24]
                flags = st[1]
                name_len = st[3]
                valid_len, = struct.unpack_from("<Q", st, 8)
                c, size = struct.unpack_from("<IQ", st, 20)
                name = "".join(g[2:32].decode("utf-16-le", "replace") for g in group[2:] if g[0] & 0x7F == 0x41)
                name = name[:name_len]
                is_dir = bool(attr & ATTR_DIR)
                deleted = is_del or dir_deleted
                path = self.join(dpath, name)
                if path in seen:
                    path = f"{path} (deleted #{pos})" if deleted else f"{path} (#{pos})"
                seen.add(path)
                times = empty_times()
                times["created"] = self._ts(cts, c10, cu)
                times["modified"] = self._ts(mts, m10, mu)
                times["accessed"] = self._ts(ats, 0, au)
                no_fat_chain = bool(flags & 0x02)
                note = None
                if deleted:
                    with self.lock:
                        note = self._note_deleted(c, size, is_dir)
                fe = FileEntry(self, {"c": c, "s": size, "d": is_dir, "del": deleted, "nfc": no_fat_chain,
                                      "de": pos}, path, name, is_dir=is_dir, size=0 if is_dir else size,
                               allocated=not deleted, deleted=deleted, times=times,
                               ids={"mft_entry": None, "mft_sequence": None, "inode": None, "parent_ref": parent_first,
                                    "first_cluster": c},
                               attributes=attr, note=note,
                               extra={"valid_data_length": valid_len, "times_local": not (cu & 0x80)})
                yield fe
                if is_dir and c >= 2 and c not in anc:
                    subdirs.append((c, path, no_fat_chain, deleted, size, first, anc | {c}))
            for sd in reversed(subdirs):
                stack.append(sd)
