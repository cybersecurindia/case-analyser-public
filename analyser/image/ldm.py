"""Windows dynamic disks (Logical Disk Manager database): simple, spanned, striped, mirrored and RAID-5 volumes.

The LDM database (PRIVHEAD -> TOCBLOCK -> VMDB -> VBLK records) lives in the last 1 MiB of an MBR dynamic disk
(partition type 0x42) or in the "LDM metadata" partition of a GPT dynamic disk. Every member disk carries a copy
of the whole disk group's database; the disk's own identity is the GUID in its PRIVHEAD. Volumes are built as

    VOLUME (VBLK 0x51)  <- COMPONENT(s) (0x32: 1 = striped, 2 = simple/spanned, 3 = RAID-5)
                        <- PARTITION(s) (0x33: start on disk, offset in component, column index) on DISK (0x34/0x44)

A volume with two components is a mirror (each component is a full copy; the first complete one is read).
RAID-5 volumes are assembled with left-asymmetric parity rotation (reported as an assumption; it can be
overridden for hardware-style testing via raidmap). Volumes whose partitions are on disks that are not present
are listed but not opened.

Format references: the Linux kernel LDM partition parser (block/partitions/ldm.c, used as format documentation
only) and Microsoft's dynamic-disk documentation. Implementation is original. Needs validation on real
Windows-created dynamic disks (see docs/validation/volume-systems.md).
"""
from __future__ import annotations

import struct
import uuid as _uuid

from .raidmap import MappedSource, RaidSource

SECTOR = 512
VBLK_COMP, VBLK_PART, VBLK_DSK3, VBLK_DSK4, VBLK_DGR3, VBLK_DGR4, VBLK_VOL = 0x32, 0x33, 0x34, 0x44, 0x35, 0x45, 0x51
FLAG_COMP_STRIPE, FLAG_PART_INDEX = 0x10, 0x08
COMP_STRIPE, COMP_BASIC, COMP_RAID = 1, 2, 3
RAID5_LAYOUT = "left-asymmetric"


def _vnum(b: bytes, p: int) -> int:
    n = b[p]
    if not 0 < n <= 8:
        return 0
    return int.from_bytes(b[p + 1:p + 1 + n], "big")


def _vstr(b: bytes, p: int) -> str:
    n = b[p]
    return b[p + 1:p + 1 + n].decode("latin-1")


def _rel(b: bytes, base: int, off: int) -> int:
    p = base + off
    if p >= len(b) or p + b[p] >= len(b):
        raise ValueError("LDM VBLK: relative offset out of range")
    return b[p] + off + 1


class PrivHead:
    def __init__(self, b: bytes, sector: int):
        self.sector = sector
        self.ver = struct.unpack_from(">HH", b, 0x0C)
        self.disk_id = b[0x30:0x70].split(b"\0")[0].decode("latin-1").lower()
        self.host_id = b[0x70:0xB0].split(b"\0")[0].decode("latin-1").lower()
        self.group_id = b[0xB0:0xF0].split(b"\0")[0].decode("latin-1").lower()
        self.group_name = b[0xF0:0x110].split(b"\0")[0].decode("latin-1")
        (self.logical_disk_start, self.logical_disk_size, self.config_start,
         self.config_size) = struct.unpack_from(">QQQQ", b, 0x11B)


def find_privhead(src, extra_sectors=()) -> PrivHead | None:
    nsec = src.size // SECTOR
    for s in (6, *extra_sectors, nsec - 1, nsec - 2048 + 1856 if nsec > 2048 else -1):
        if s < 0 or s >= nsec:
            continue
        try:
            b = src.read_at(s * SECTOR, SECTOR)
        except Exception:  # noqa: BLE001
            continue
        if b[:8] == b"PRIVHEAD":
            return PrivHead(b, s)
    return None


class Database:
    """Parsed VBLKs of one disk group (as stored on one member disk)."""

    def __init__(self):
        self.disks: dict[int, dict] = {}
        self.parts: dict[int, dict] = {}
        self.comps: dict[int, dict] = {}
        self.vols: dict[int, dict] = {}
        self.groups: dict[int, dict] = {}
        self.seq = 0
        self.errors: list[str] = []


def read_database(src, ph: PrivHead) -> Database:
    db = Database()
    base = ph.config_start * SECTOR
    vmdb = src.read_at(base + 17 * SECTOR, SECTOR)
    if vmdb[:4] != b"VMDB":
        db.errors.append("VMDB header not found at config_start + 17 sectors")
        return db
    db.seq, size, offset = struct.unpack_from(">III", vmdb, 4)
    if size not in (128, 256, 512, 1024) or offset % size:
        db.errors.append(f"implausible VBLK size {size} / offset {offset}")
        return db
    first, last = offset // size, db.seq
    raw = src.read_at(base + 17 * SECTOR, (last + 1) * size)
    frags: dict[int, dict] = {}
    for k in range(first, last + 1):
        v = raw[k * size:(k + 1) * size]
        if len(v) < size or v[:4] != b"VBLK":
            continue
        group, rec, num = struct.unpack_from(">IHH", v, 8)
        if num == 0:
            continue
        if num == 1:
            _add(db, v)
        elif 1 < num <= 4 and rec < num:
            frags.setdefault(group, {"num": num})[rec] = v
    for g, f in sorted(frags.items()):
        n = f["num"]
        if all(i in f for i in range(n)):
            buf = f[0][:16] + b"".join(f[i][16:] for i in range(n))
            _add(db, buf)
        else:
            db.errors.append(f"incomplete multi-part VBLK group {g}")
    return db


def _add(db: Database, b: bytes) -> None:
    try:
        flags, typ = b[0x12], b[0x13]
        r_objid = _rel(b, 0x18, 0)
        obj = _vnum(b, 0x18)
        r_name = _rel(b, 0x18, r_objid)
        name = _vstr(b, 0x18 + r_objid)
        rec = {"id": obj, "name": name, "flags": flags, "type": typ}
        if typ == VBLK_COMP:
            r_vstate = _rel(b, 0x18, r_name)
            r_child = _rel(b, 0x1D, r_vstate)
            r_parent = _rel(b, 0x2D, r_child)
            rec.update(state=_vstr(b, 0x18 + r_name), ctype=b[0x18 + r_vstate], children=_vnum(b, 0x1D + r_vstate),
                       parent=_vnum(b, 0x2D + r_child), chunk=0, columns=0)
            if flags & FLAG_COMP_STRIPE:
                r_stripe = _rel(b, 0x2E, r_parent)
                rec["chunk"] = _vnum(b, 0x2E + r_parent)
                rec["columns"] = _vnum(b, 0x2E + r_stripe)
            db.comps[obj] = rec
        elif typ == VBLK_PART:
            r_size = _rel(b, 0x34, r_name)
            r_parent = _rel(b, 0x34, r_size)
            r_disk = _rel(b, 0x34, r_parent)
            rec.update(start=struct.unpack_from(">Q", b, 0x24 + r_name)[0],
                       volume_offset=struct.unpack_from(">Q", b, 0x2C + r_name)[0], size=_vnum(b, 0x34 + r_name),
                       parent=_vnum(b, 0x34 + r_size), disk=_vnum(b, 0x34 + r_parent),
                       index=b[0x35 + r_disk] if flags & FLAG_PART_INDEX else 0)
            db.parts[obj] = rec
        elif typ == VBLK_DSK3:
            rec["guid"] = _vstr(b, 0x18 + r_name).lower()
            db.disks[obj] = rec
        elif typ == VBLK_DSK4:
            rec["guid"] = str(_uuid.UUID(bytes=bytes(b[0x18 + r_name:0x28 + r_name])))
            db.disks[obj] = rec
        elif typ in (VBLK_DGR3, VBLK_DGR4):
            db.groups[obj] = rec
        elif typ == VBLK_VOL:
            r_vtype = _rel(b, 0x18, r_name)
            r_ddl = _rel(b, 0x18, r_vtype)
            r_child = _rel(b, 0x2D, r_ddl)
            r_size = _rel(b, 0x3D, r_child)
            rec.update(vtype=_vstr(b, 0x18 + r_name), state=b[0x18 + r_ddl:0x18 + r_ddl + 14].split(b"\0")[0]
                       .decode("latin-1"), children=_vnum(b, 0x2D + r_ddl), size=_vnum(b, 0x3D + r_child),
                       ptype=b[0x41 + r_size], guid=str(_uuid.UUID(bytes=bytes(b[0x42 + r_size:0x52 + r_size]))))
            db.vols[obj] = rec
    except (ValueError, IndexError, struct.error) as e:
        db.errors.append(f"VBLK could not be parsed: {e}")


class DynamicDisk:
    """One member disk: its PRIVHEAD and its copy of the database."""

    def __init__(self, src, ph: PrivHead, db: Database, name: str = ""):
        self.src, self.ph, self.db, self.name = src, ph, db, name


def probe(src, extra_sectors=()) -> DynamicDisk | None:
    ph = find_privhead(src, extra_sectors)
    if ph is None:
        return None
    return DynamicDisk(src, ph, read_database(src, ph))


class DynVolume:
    def __init__(self, rec: dict, source, report: dict):
        self.rec, self.source, self.report = rec, source, report
        self.name = rec.get("name") or f"Volume{rec['id']}"
        self.size = rec.get("size", 0) * SECTOR


def assemble(disks: list[DynamicDisk]) -> tuple[list[DynVolume], dict]:
    """All volumes of the disk group(s) represented by ``disks`` (the newest database copy is used)."""
    if not disks:
        return [], {}
    ref = max(disks, key=lambda d: d.db.seq)
    db = ref.db
    by_guid = {d.ph.disk_id: d for d in disks}
    present = {oid: by_guid.get(rec.get("guid", "").lower()) for oid, rec in db.disks.items()}
    out = []
    for vid, vol in sorted(db.vols.items(), key=lambda kv: kv[0]):
        comps = [c for c in db.comps.values() if c["parent"] == vid]
        comps.sort(key=lambda c: c["id"])
        rep = {"type": "ldm", "volume_name": vol["name"], "volume_type": vol.get("vtype"), "state": vol.get("state"),
               "size": vol["size"] * SECTOR, "components": len(comps), "partition_type": vol.get("ptype"),
               "volume_guid": vol.get("guid"), "disk_group": ref.ph.group_name or ref.ph.group_id}
        sources, errors, layouts = [], [], []
        for c in comps:
            parts = [p for p in db.parts.values() if p["parent"] == c["id"]]
            missing = sorted({db.disks.get(p["disk"], {}).get("name", str(p["disk"])) for p in parts
                              if present.get(p["disk"]) is None})
            kind = {COMP_STRIPE: "striped", COMP_BASIC: "spanned" if len(parts) > 1 else "simple",
                    COMP_RAID: "raid5"}.get(c["ctype"], f"type {c['ctype']}")
            layouts.append(kind)

            def loc(p):
                d = present.get(p["disk"])
                return (d.src, (d.ph.logical_disk_start + p["start"]) * SECTOR) if d else (None, 0)
            try:
                if c["ctype"] == COMP_BASIC:
                    parts.sort(key=lambda p: p["volume_offset"])
                    ext = []
                    for p in parts:
                        s, o = loc(p)
                        ext.append((p["size"] * SECTOR, s, o))
                    src = MappedSource(ext, f"LDM {vol['name']}", "dynamic disk not present")
                    if missing:
                        raise ValueError(f"partitions on missing disk(s) {', '.join(missing)}")
                elif c["ctype"] in (COMP_STRIPE, COMP_RAID):
                    parts.sort(key=lambda p: (p["index"], p["volume_offset"]))
                    mem = [loc(p) for p in parts]
                    lvl = "0" if c["ctype"] == COMP_STRIPE else "5"
                    src = RaidSource(lvl, [m[0] for m in mem], (c["chunk"] or 128) * SECTOR, layout=RAID5_LAYOUT,
                                     offsets=[m[1] for m in mem], member_size=min(p["size"] for p in parts) * SECTOR,
                                     size=vol["size"] * SECTOR, name=f"LDM {vol['name']}")
                    if missing and lvl == "0":
                        raise ValueError(f"stripe members on missing disk(s) {', '.join(missing)}")
                    if lvl == "5":
                        rep["raid5_layout_assumed"] = RAID5_LAYOUT
                        if missing:
                            rep["degraded"] = True
                else:
                    raise ValueError(f"unknown component type {c['ctype']}")
                sources.append(src)
            except Exception as e:  # noqa: BLE001
                errors.append(f"component {c['name'] or c['id']} ({kind}): {e}")
        rep["layout"] = "mirrored" if len(comps) > 1 else (layouts[0] if layouts else "?")
        if len(comps) > 1:
            rep["mirror_components_usable"] = len(sources)
        if errors:
            rep["component_errors"] = errors
        src = sources[0] if sources else None
        if src is not None and src.size > vol["size"] * SECTOR > 0:
            src = MappedSource([(vol["size"] * SECTOR, src, 0)], f"LDM {vol['name']}")
        out.append(DynVolume(vol, src, rep))
    info = {"type": "ldm", "disk_group": ref.ph.group_name, "disk_group_id": ref.ph.group_id,
            "disks": [{"name": r.get("name"), "guid": r.get("guid"), "present": present.get(o) is not None}
                      for o, r in sorted(db.disks.items())], "database_sequence": db.seq, "errors": db.errors}
    return out, info
