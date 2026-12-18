"""Linux md software RAID (mdadm): superblock 0.90 / 1.0 / 1.1 / 1.2 parsing and read-only array assembly.

Supported levels: linear, RAID-0 (equal-size members), RAID-1, RAID-4, RAID-5 (all md layouts, default
left-symmetric), RAID-6 (left-symmetric; one missing member), RAID-10 "near" layouts (default near=2).
Degraded arrays are assembled when the redundancy allows it (e.g. RAID-5 with one member missing: the missing
member's chunks are rebuilt by XOR on the fly - nothing is written anywhere).

Members are grouped by the array (set) UUID; the member's role (slot) comes from the superblock, so member images
can be supplied in any order. When several superblocks claim the same slot, the one with the highest event
counter wins (stale members are reported, not used).

Format references: the md on-disk superblock layout (include/uapi/linux/raid/md_p.h in the Linux kernel, used
only as format documentation) and mdadm's documentation (md(4)). Implementation is original.
"""
from __future__ import annotations

import struct
import uuid as _uuid

from .raidmap import RAID5_LAYOUT_NAMES, RaidSource

MD_MAGIC = 0xA92B4EFC
LEVELS = {-1: "linear", 0: "0", 1: "1", 4: "4", 5: "5", 6: "6", 10: "10", -4: "multipath", -5: "faulty"}


class MdMember:
    """One md component (a partition / disk carrying an md superblock)."""

    def __init__(self, src, info: dict):
        self.src = src
        self.info = info

    @property
    def array_uuid(self) -> str:
        return self.info["array_uuid"]

    @property
    def role(self) -> int | None:
        return self.info.get("role")

    def __repr__(self) -> str:
        return f"<MdMember {self.info.get('version')} {self.array_uuid} role={self.role}>"


def _uuid_str(b: bytes) -> str:
    return str(_uuid.UUID(bytes=bytes(b)))


def _csum_1(sb: bytes, nbytes: int) -> int:
    data = bytearray(sb[:nbytes])
    data[216:220] = b"\0\0\0\0"
    s = 0
    n4 = len(data) // 4
    for (w,) in struct.iter_unpack("<I", bytes(data[:n4 * 4])):
        s += w
    if len(data) % 4 >= 2:
        s += struct.unpack_from("<H", data, n4 * 4)[0]
    return ((s & 0xFFFFFFFF) + (s >> 32)) & 0xFFFFFFFF


def _parse_v1(sb: bytes, sb_offset: int, minor: int) -> dict | None:
    if len(sb) < 256 or struct.unpack_from("<I", sb, 0)[0] != MD_MAGIC or struct.unpack_from("<I", sb, 4)[0] != 1:
        return None
    feature_map = struct.unpack_from("<I", sb, 8)[0]
    level, layout = struct.unpack_from("<iI", sb, 72)
    size, chunk, raid_disks = struct.unpack_from("<QII", sb, 80)
    data_offset, data_size, super_offset = struct.unpack_from("<QQQ", sb, 128)
    dev_number = struct.unpack_from("<I", sb, 160)[0]
    events = struct.unpack_from("<Q", sb, 200)[0]
    csum, max_dev = struct.unpack_from("<II", sb, 216)
    if max_dev > 1920 or raid_disks > 1920:
        return None
    roles = list(struct.unpack_from(f"<{max_dev}H", sb, 256)) if len(sb) >= 256 + 2 * max_dev else []
    role = roles[dev_number] if dev_number < len(roles) else None
    name = sb[32:64].split(b"\0")[0].decode("utf-8", "replace")
    ctime = struct.unpack_from("<Q", sb, 64)[0] & 0xFFFFFFFFFF
    utime = struct.unpack_from("<Q", sb, 192)[0] & 0xFFFFFFFFFF
    info = {"version": f"1.{minor}", "array_uuid": _uuid_str(sb[16:32]), "name": name, "level": LEVELS.get(level,
            str(level)), "layout": layout, "chunk": chunk * 512, "raid_disks": raid_disks, "member_size": size * 512,
            "data_offset": data_offset * 512, "data_size": data_size * 512, "super_offset": sb_offset,
            "device_uuid": _uuid_str(sb[168:184]), "dev_number": dev_number, "events": events,
            "ctime": ctime or None, "utime": utime or None, "feature_map": feature_map,
            "checksum_ok": _csum_1(sb, 256 + 2 * max_dev) == csum}
    if role is None or role >= 0xFFFE:
        info["role"] = None
        info["state"] = "faulty" if role == 0xFFFE else "spare"
    else:
        info["role"] = role
        info["state"] = "active"
    if feature_map & 0x4:
        info["reshape_in_progress"] = True
    return info


def _parse_v090(sb: bytes, sb_offset: int) -> dict | None:
    if len(sb) < 4096 or struct.unpack_from("<I", sb, 0)[0] != MD_MAGIC or struct.unpack_from("<I", sb, 4)[0] != 0:
        return None
    w = struct.unpack_from("<1024I", sb, 0)
    level = struct.unpack_from("<i", sb, 7 * 4)[0]
    set_uuid = struct.pack("<IIII", w[5], w[13], w[14], w[15])
    raid_disks = w[10]
    this = w[992:997]       # number, major, minor, raid_disk, state
    role = this[3]
    state = this[4]
    events = (w[40] << 32) | w[39]          # little-endian superblock: events_lo (word 39) then events_hi
    s = sum(w) - w[38]
    s = ((s & 0xFFFFFFFF) + (s >> 32)) & 0xFFFFFFFF
    info = {"version": "0.90", "array_uuid": _uuid_str(set_uuid), "name": "", "level": LEVELS.get(level, str(level)),
            "layout": w[64], "chunk": w[65], "raid_disks": raid_disks, "member_size": w[8] * 1024,
            "data_offset": 0, "data_size": w[8] * 1024, "super_offset": sb_offset, "device_uuid": None,
            "dev_number": this[0], "events": events, "ctime": w[6] or None, "utime": w[32] or None,
            "checksum_ok": s == w[38], "md_minor": w[11]}
    if state & 1 or role >= raid_disks:          # MD_DISK_FAULTY or spare slot
        info["role"] = None
        info["state"] = "faulty" if state & 1 else "spare"
    else:
        info["role"] = role
        info["state"] = "active"
    return info


def probe(src) -> MdMember | None:
    """The md superblock of ``src`` (1.2 at 4 KiB, 1.1 at 0, 1.0 / 0.90 near the end) or None."""
    size = src.size
    cands = [(4096, 2), (0, 1)]
    if size >= 8192:
        cands.append(((((size >> 9) - 16) & ~7) << 9, 0))
    for off, minor in cands:
        if off < 0 or off + 512 > size:
            continue
        try:
            sb = src.read_at(off, 4096)
        except Exception:  # noqa: BLE001
            continue
        info = _parse_v1(sb, off, minor)
        if info:
            return MdMember(src, info)
    if size >= 128 * 1024:
        off = (size & ~(65536 - 1)) - 65536
        try:
            sb = src.read_at(off, 4096)
        except Exception:  # noqa: BLE001
            return None
        info = _parse_v090(sb, off)
        if info:
            return MdMember(src, info)
    return None


def assemble(members: list[MdMember], name: str = "") -> tuple[RaidSource | None, dict]:
    """Assemble one array from members of the same array UUID. Returns (source or None, report)."""
    if not members:
        return None, {"error": "no members"}
    ref = max(members, key=lambda m: (m.info.get("events") or 0, m.info.get("state") == "active"))
    i = ref.info
    n = i["raid_disks"]
    slots: list[MdMember | None] = [None] * n
    stale, spares = [], []
    for m in sorted(members, key=lambda m: -(m.info.get("events") or 0)):
        r = m.role
        if r is None or r >= n:
            spares.append(m.info.get("device_uuid") or m.info.get("dev_number"))
            continue
        if slots[r] is not None:
            stale.append(m.info.get("device_uuid") or r)
            continue
        if (m.info.get("events") or 0) + 1 < (i.get("events") or 0):
            stale.append(m.info.get("device_uuid") or r)       # out of date: was kicked out of the array
            continue
        slots[r] = m
    level = i["level"]
    report = {"type": "md", "array_uuid": i["array_uuid"], "name": i.get("name") or name, "metadata_version":
              i["version"], "level": level, "raid_disks": n, "chunk": i["chunk"], "events": i.get("events"),
              "present_roles": [k for k, s in enumerate(slots) if s is not None],
              "missing_roles": [k for k, s in enumerate(slots) if s is None], "stale_members": stale,
              "spares": spares, "checksum_ok": all(m.info.get("checksum_ok") for m in members)}
    if level in ("5", "6", "4"):
        report["layout"] = "parity-last" if level == "4" else RAID5_LAYOUT_NAMES.get(i["layout"], i["layout"])
    near = 2
    if level == "10":
        lay = i["layout"]
        near, far = lay & 0xFF, (lay >> 8) & 0xFF
        report["layout"] = f"near={near} far={far}" + (" offset" if lay & 0x10000 else "")
        if far != 1 or lay & 0x10000:
            report["error"] = "md RAID-10 'far' / 'offset' layouts are not supported (only 'near' copies)"
            return None, report
    if level in ("multipath", "faulty") or level not in ("linear", "0", "1", "4", "5", "6", "10"):
        report["error"] = f"md level {level} is not supported"
        return None, report
    if i.get("reshape_in_progress"):
        report["error"] = "the array was being reshaped when imaged; reshape positions are not reconstructed"
        return None, report
    srcs = [s.src if s else None for s in slots]
    offs = [s.info["data_offset"] if s else 0 for s in slots]
    if level == "0":
        sizes = {(s.src.size - s.info["data_offset"]) // max(1, i["chunk"]) for s in slots if s}
        if len(sizes) > 1:
            report["note"] = ("members have different sizes: md uses extra 'zones' past the smallest member; only "
                              "the first zone (equal-size part) is reconstructed")
    if level == "linear":
        ext_sizes = [(s.info["data_size"] or (s.src.size - s.info["data_offset"])) if s else 0 for s in slots]
        from .raidmap import MappedSource
        if any(s is None for s in slots):
            report["error"] = f"linear array: member(s) {report['missing_roles']} missing"
        src = MappedSource([(sz, s.src if s else None, o) for sz, s, o in zip(ext_sizes, slots, offs)],
                           f"md {report['name'] or report['array_uuid']}", "missing md linear member")
        report["size"] = src.size
        return src, report
    member_size = i["member_size"] or i["data_size"]
    if not member_size:
        member_size = min((s.src.size - s.info["data_offset"]) for s in slots if s)
    try:
        src = RaidSource(level, srcs, i["chunk"] or 65536, layout=i["layout"] if level in ("5", "6") else 2,
                         offsets=offs, member_size=member_size, near=near,
                         name=f"md {report['name'] or report['array_uuid']}")
    except Exception as e:  # noqa: BLE001 - too many members missing etc.
        report["error"] = str(e)
        return None, report
    report["size"] = src.size
    report["degraded"] = bool(report["missing_roles"])
    return src, report


def group(members: list[MdMember]) -> dict[str, list[MdMember]]:
    out: dict[str, list[MdMember]] = {}
    for m in members:
        out.setdefault(m.array_uuid, []).append(m)
    return out
