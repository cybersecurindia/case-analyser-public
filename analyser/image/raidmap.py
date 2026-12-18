"""Read-only RAID / concatenation mappings over several Sources, and hardware-RAID parameter testing.

Used by the software volume systems (md RAID, LVM, Windows LDM) and by examiner-supplied hardware RAID
reconstruction ("X-Ways style": member order, stripe size, level, parity rotation, start offset).

Every mapping is a pure function of its parameters: the same members and parameters always give the same bytes.
Nothing is ever written to a member. A member may be ``None`` (missing disk): RAID-1/5/6/10 reads are then
served from the redundancy where possible; anything that cannot be reconstructed raises :class:`ImageReadError`
naming the virtual offset (it is never silently zero-filled).

Layouts (names as in Linux md, which also covers the common hardware layouts):

  RAID-5  left-asymmetric (0), right-asymmetric (1), left-symmetric (2, md default), right-symmetric (3),
          parity-first (4), parity-last (5 / RAID-4)
  RAID-6  left-symmetric only (md default); degraded reads only when a DATA member or P is missing
  RAID-10 "near" copies (md default near=2); hardware "striped mirrors" (RAID 1+0) is near=2 with pairs adjacent
"""
from __future__ import annotations

import itertools
import struct
from typing import Iterable, Sequence

from .errors import ImageReadError

RAID5_LAYOUTS = {"left-asymmetric": 0, "right-asymmetric": 1, "left-symmetric": 2, "right-symmetric": 3,
                 "parity-first": 4, "parity-last": 5}
RAID5_LAYOUT_NAMES = {v: k for k, v in RAID5_LAYOUTS.items()}


def _xor(blocks: Sequence[bytes], n: int) -> bytes:
    acc = 0
    for b in blocks:
        if len(b) < n:
            b = b + b"\0" * (n - len(b))
        acc ^= int.from_bytes(b[:n], "little")
    return acc.to_bytes(n, "little")


def _read_full(src, off: int, n: int, what: str) -> bytes:
    data = src.read_at(off, n)
    if len(data) < n:          # past the end of a member: treat as zeros (members are often a few sectors short)
        data = data + b"\0" * (n - len(data))
    return data


class MappedSource:
    """Concatenation of extents ``(length, source, source_offset)``; ``source=None`` is a gap that cannot be read
    (e.g. a missing LVM physical volume) and raises ImageReadError."""

    def __init__(self, extents: Iterable[tuple[int, object, int]], name: str = "", missing_note: str = ""):
        self.extents = []
        pos = 0
        for length, src, soff in extents:
            if length <= 0:
                continue
            self.extents.append((pos, length, src, soff))
            pos += length
        self.size = pos
        self.name = name
        self.missing_note = missing_note

    def read_at(self, offset: int, size: int) -> bytes:
        if offset >= self.size or size <= 0:
            return b""
        end = min(self.size, offset + size)
        out = []
        pos = offset
        lo, hi = 0, len(self.extents) - 1
        while lo < hi:                      # binary search for the first extent
            mid = (lo + hi + 1) // 2
            if self.extents[mid][0] <= pos:
                lo = mid
            else:
                hi = mid - 1
        i = lo
        while pos < end and i < len(self.extents):
            start, length, src, soff = self.extents[i]
            rel = pos - start
            n = min(end - pos, length - rel)
            if src is None:
                raise ImageReadError(f"{self.name or 'volume'}: bytes {pos}..{pos + n} lie on a missing member"
                                     f"{' (' + self.missing_note + ')' if self.missing_note else ''}",
                                     offset=pos, length=n, where=self.name)
            out.append(_read_full(src, soff + rel, n, self.name))
            pos += n
            i += 1
        return b"".join(out)


class RaidSource:
    """RAID-0/1/4/5/6/10 / linear over ``members`` (Sources or None). ``offsets[i]``: byte offset of the data area
    in member i (md data_offset, hardware start offset). ``chunk``: stripe unit in bytes. ``size``: the array
    size in bytes (computed from ``member_size`` when omitted)."""

    def __init__(self, level, members: Sequence, chunk: int = 65536, *, layout: int | str = 2,
                 offsets: Sequence[int] | None = None, member_size: int | None = None, size: int | None = None,
                 near: int = 2, name: str = ""):
        self.level = str(level).lower().replace("raid", "")
        if self.level in ("linear", "jbod", "span", "-1"):
            self.level = "linear"
        self.members = list(members)
        self.n = len(self.members)
        self.chunk = int(chunk) if chunk else 65536
        self.layout = RAID5_LAYOUTS.get(layout, layout) if isinstance(layout, str) else int(layout)
        self.offsets = list(offsets) if offsets is not None else [0] * self.n
        self.near = max(1, int(near))
        self.name = name or f"RAID-{self.level}"
        if self.n == 0:
            raise ValueError("a RAID needs at least one member")
        avail = [m.size - o for m, o in zip(self.members, self.offsets) if m is not None]
        if member_size is None:
            member_size = min(avail) if avail else 0
        self.member_size = (member_size // self.chunk) * self.chunk if self.level not in ("1", "linear") else member_size
        if size is None:
            size = self._computed_size()
        self.size = int(size)
        missing = [i for i, m in enumerate(self.members) if m is None]
        self.missing = missing
        self._check_degraded()

    # ------------------------------------------------------------------ geometry
    def data_disks(self) -> int:
        return {"0": self.n, "1": 1, "4": self.n - 1, "5": self.n - 1, "6": self.n - 2,
                "10": max(1, self.n // self.near) if self.n % self.near == 0 else self.n / self.near,
                "linear": self.n}.get(self.level, self.n)

    def _computed_size(self) -> int:
        if self.level == "linear":
            return sum(((m.size - o) if m is not None else 0) for m, o in zip(self.members, self.offsets))
        if self.level == "10":
            return int(self.member_size * self.n // self.near)
        return int(self.member_size * self.data_disks())

    def _check_degraded(self) -> None:
        k = len(self.missing)
        if not k:
            return
        tolerated = {"0": 0, "linear": 0, "1": self.n - 1, "4": 1, "5": 1, "6": 2}.get(self.level, None)
        if self.level == "10":
            tolerated = self.near - 1
        if tolerated is not None and k > tolerated:
            raise ImageReadError(f"{self.name}: {k} of {self.n} members are missing; RAID-{self.level} cannot be "
                                 "reconstructed (only reads of present data would be possible)", where=self.name)
        if self.level == "6" and k > 1:
            raise ImageReadError(f"{self.name}: RAID-6 reconstruction with two missing members needs Q-syndrome "
                                 "(Reed-Solomon) recovery, which is not implemented", where=self.name)

    def describe(self) -> dict:
        d = {"level": self.level, "members": self.n, "chunk": self.chunk, "size": self.size,
             "member_data_size": self.member_size, "member_offsets": self.offsets, "missing_members": self.missing,
             "degraded": bool(self.missing)}
        if self.level in ("4", "5", "6"):
            d["layout"] = RAID5_LAYOUT_NAMES.get(self.layout, self.layout) if self.level != "4" else "parity-last"
        if self.level == "10":
            d["near_copies"] = self.near
        return d

    # ------------------------------------------------------------------ reads
    def read_at(self, offset: int, size: int) -> bytes:
        if offset >= self.size or size <= 0:
            return b""
        end = min(self.size, offset + size)
        if self.level == "linear":
            return self._linear(offset, end)
        if self.level == "1":
            return self._mirror(offset, end - offset)
        out = []
        pos = offset
        while pos < end:
            c, within = divmod(pos, self.chunk)
            n = min(end - pos, self.chunk - within)
            out.append(self._chunk_read(c, within, n, pos))
            pos += n
        return b"".join(out)

    def _member(self, i: int, off: int, n: int) -> bytes:
        return _read_full(self.members[i], self.offsets[i] + off, n, self.name)

    def _linear(self, offset: int, end: int) -> bytes:
        ext = [((m.size - o) if m is not None else 0, m, o) for m, o in zip(self.members, self.offsets)]
        return MappedSource(ext, self.name, "missing linear member").read_at(offset, end - offset)

    def _mirror(self, offset: int, n: int) -> bytes:
        for i, m in enumerate(self.members):
            if m is not None:
                return self._member(i, offset, n)
        raise ImageReadError(f"{self.name}: all mirror members are missing", offset=offset, where=self.name)

    def _chunk_read(self, c: int, within: int, n: int, vpos: int) -> bytes:
        lv = self.level
        if lv == "0":
            row, disk = divmod(c, self.n)
            if self.members[disk] is None:
                raise ImageReadError(f"{self.name}: RAID-0 data at {vpos} lies on missing member {disk}",
                                     offset=vpos, length=n, where=self.name)
            return self._member(disk, row * self.chunk + within, n)
        if lv == "10":
            for k in range(self.near):
                p = c * self.near + k
                disk, row = p % self.n, p // self.n
                if self.members[disk] is not None:
                    return self._member(disk, row * self.chunk + within, n)
            raise ImageReadError(f"{self.name}: all copies of RAID-10 chunk {c} are missing", offset=vpos,
                                 where=self.name)
        if lv in ("4", "5"):
            dd_n = self.n - 1
            row, idx = divmod(c, dd_n)
            pd, dd = self.parity_disk(row), self.data_disk(row, idx)
            moff = row * self.chunk + within
            if self.members[dd] is not None:
                return self._member(dd, moff, n)
            others = [self._member(i, moff, n) for i in range(self.n) if i != dd]
            return _xor(others, n)
        if lv == "6":
            dd_n = self.n - 2
            row, idx = divmod(c, dd_n)
            pd = self.n - 1 - (row % self.n)
            qd = (pd + 1) % self.n
            dd = (pd + 2 + idx) % self.n
            moff = row * self.chunk + within
            if self.members[dd] is not None:
                return self._member(dd, moff, n)
            if self.members[pd] is None:
                raise ImageReadError(f"{self.name}: RAID-6 data and P parity missing at {vpos} (Q recovery not "
                                     "implemented)", offset=vpos, where=self.name)
            others = [self._member(i, moff, n) for i in range(self.n) if i not in (dd, qd)]
            return _xor(others, n)
        raise ImageReadError(f"{self.name}: RAID level {lv} is not supported", where=self.name)

    def parity_disk(self, row: int) -> int:
        n, lay = self.n, (5 if self.level == "4" else self.layout)
        if lay in (0, 2):
            return (n - 1) - (row % n)
        if lay in (1, 3):
            return row % n
        if lay == 4:
            return 0
        return n - 1

    def data_disk(self, row: int, idx: int) -> int:
        n, lay = self.n, (5 if self.level == "4" else self.layout)
        pd = self.parity_disk(row)
        if lay in (2, 3):
            return (pd + 1 + idx) % n
        if lay == 4:
            return idx + 1
        if lay == 5:
            return idx
        return idx + 1 if idx >= pd else idx


# ============================================================================ hardware RAID parameter testing

def _boot_checks(src, base: int) -> tuple[int, list[str]]:
    """Score a file-system start at ``base`` of the reconstructed disk. Returns (points, notes)."""
    pts, notes = 0, []
    b = src.read_at(base, 4096)
    if len(b) < 512:
        return 0, notes
    if b[3:11] == b"NTFS    " and b[510:512] == b"\x55\xaa":
        pts += 10
        notes.append("NTFS boot sector")
        bps = struct.unpack_from("<H", b, 11)[0] or 512
        spc = b[13]
        cl = bps * (spc if spc < 0x80 else 1)
        mft = struct.unpack_from("<Q", b, 0x30)[0] * cl
        mirr = struct.unpack_from("<Q", b, 0x38)[0] * cl
        rs = b[0x40]
        rec = (1 << (256 - rs)) if rs >= 0x80 else rs * cl
        rec = rec if 256 <= rec <= 65536 else 1024
        good = 0
        raw = src.read_at(base + mft, rec * 256)
        for k in range(min(256, len(raw) // rec)):
            r = raw[k * rec:(k + 1) * rec]
            if r[:4] == b"FILE" and struct.unpack_from("<I", r, 0x2C)[0] == k:
                good += 1
        if good:
            notes.append(f"{good}/256 MFT records carry their own record number")
        pts += good
        m0 = src.read_at(base + mft, rec * 4)
        m1 = src.read_at(base + mirr, rec * 4)
        if m0[:4] == b"FILE" and m0 == m1:
            pts += 20
            notes.append("$MFTMirr equals the first $MFT records")
        b2 = src.read_at(base + struct.unpack_from("<Q", b, 0x28)[0] * bps, 512)   # backup boot sector at the end
        if b2[:512] == b[:512]:
            pts += 10
            notes.append("backup NTFS boot sector matches")
        return pts, notes
    if b[1080:1082] == b"\x53\xef":
        pts += 10
        notes.append("ext superblock")
        bs = 1024 << min(6, struct.unpack_from("<I", b, 1024 + 24)[0])
        bpg = struct.unpack_from("<I", b, 1024 + 32)[0]
        nblocks = struct.unpack_from("<I", b, 1024 + 4)[0]
        if bpg:
            first = struct.unpack_from("<I", b, 1024 + 20)[0]
            ngroups = max(1, -(-(nblocks - first) // bpg))
            sparse = struct.unpack_from("<I", b, 1024 + 100)[0] & 1
            groups = [g for g in (1, 3, 5, 7, 9, 25, 27, 49, 81, 125, 243, 343) if g < ngroups] if sparse else \
                list(range(1, min(ngroups, 33)))
            for g in groups:
                s = src.read_at(base + (first + g * bpg) * bs, 1024)
                if len(s) >= 58 and s[56:58] == b"\x53\xef":
                    pts += 10
                    notes.append(f"backup superblock in group {g}")
        return pts, notes
    if b[0] in (0xEB, 0xE9) and b[510:512] == b"\x55\xaa":
        bps = struct.unpack_from("<H", b, 11)[0]
        res = struct.unpack_from("<H", b, 14)[0]
        nf = b[16]
        if bps in (512, 1024, 2048, 4096) and res and nf in (1, 2):
            pts += 10
            notes.append("FAT boot sector")
            fatsz = struct.unpack_from("<H", b, 22)[0] or struct.unpack_from("<I", b, 36)[0]
            if nf == 2 and fatsz:
                n = min(fatsz * bps, 1 << 20)
                f1 = src.read_at(base + res * bps, n)
                f2 = src.read_at(base + (res + fatsz) * bps, n)
                if f1 == f2 and f1[:1] in (b"\xf8", b"\xf0") and any(f1[4:]):
                    pts += 20 + min(20, n // 4096)
                    notes.append("both FAT copies are identical")
                elif f1 != f2 and f1[:1] in (b"\xf8", b"\xf0"):
                    same = sum(1 for i in range(0, n, 512) if f1[i:i + 512] == f2[i:i + 512])
                    pts += same * 20 // max(1, n // 512)
                    notes.append(f"FAT copies agree in {same}/{max(1, n // 512)} sectors")
        return pts, notes
    return 0, notes


def score_disk(src) -> dict:
    """Structural plausibility of a reconstructed disk: partition table + file-system checks at each start."""
    from .volumes import parse_gpt, parse_mbr
    pts, notes = 0, []
    starts = [0]
    try:
        parts = parse_gpt(src)
        if parts:
            pts += 10
            notes.append("GPT header")
        else:
            parts = parse_mbr(src)
            if parts:
                pts += 5
                notes.append("MBR partition table")
    except Exception:  # noqa: BLE001 - garbage geometry
        parts = None
    if parts:
        starts = [p.offset for p in parts if 0 < p.offset < src.size][:8]
    for s in starts:
        p, n = _boot_checks(src, s)
        pts += p
        notes.extend(f"@{s}: {x}" for x in n)
    return {"score": pts, "evidence": notes}


def test_parameters(members: Sequence, *, levels: Iterable[str] = ("0", "5"), chunks: Iterable[int] = (
        16384, 32768, 65536, 131072, 262144, 524288, 1048576), layouts: Iterable[str] = (
        "left-symmetric", "left-asymmetric", "right-symmetric", "right-asymmetric"), offsets: Iterable[int] = (0,),
        orders: Iterable[Sequence[int]] | None = None, max_candidates: int = 5000, top: int = 10) -> dict:
    """Try candidate hardware-RAID parameter sets and rank them by structural plausibility (see score_disk).

    ``members`` are Sources in any order (a ``None`` entry is a missing disk). Orders default to every permutation
    (capped by ``max_candidates``). Deterministic: candidates are enumerated in a fixed order and ties are
    broken by that order. The result is an investigative aid: the examiner confirms the chosen parameters by
    browsing the reconstructed volume."""
    n = len(members)
    if orders is None:
        orders = list(itertools.permutations(range(n)))
    else:
        orders = [tuple(o) for o in orders]
    results, tried = [], 0
    for level in levels:
        lv = str(level).replace("raid", "")
        lays = list(layouts) if lv == "5" else [None]
        ords = orders
        for chunk in chunks:
            for lay in lays:
                for off in offsets:
                    for order in ords:
                        if tried >= max_candidates:
                            break
                        tried += 1
                        mem = [members[i] if i is not None and i >= 0 else None for i in order]
                        try:
                            rs = RaidSource(lv, mem, chunk, layout=lay or 2, offsets=[off] * n)
                            sc = score_disk(rs)
                        except Exception as e:  # noqa: BLE001 - degenerate combination
                            sc = {"score": 0, "evidence": [f"error: {e}"]}
                        results.append({"level": lv, "chunk": chunk, "layout": lay, "start_offset": off,
                                        "order": list(order), "score": sc["score"], "evidence": sc["evidence"],
                                        "rank_key": tried})
    results.sort(key=lambda r: (-r["score"], r["rank_key"]))
    for r in results:
        r.pop("rank_key", None)
    best = results[0]["score"] if results else 0
    ties = sum(1 for r in results if r["score"] == best) if best else 0
    return {"tried": tried, "capped": tried >= max_candidates, "candidates": results[:top],
            "best_score": best, "top_score_ties": ties, "unique": ties == 1,
            "note": "Ranking is a heuristic aid (file-system structures found at the expected offsets); verify the "
                    "chosen parameters by browsing the reconstructed volume and checking known files."}
