"""Linux LVM2: physical-volume label, metadata text area -> volume groups / logical volumes (read-only).

Supported segment types: ``striped`` (linear = 1 stripe, and N-way striped), ``mirror`` / ``raid1`` (read from the
first complete image), ``linear``/``zero``/``error`` trivially. Thin pools / thin volumes, snapshots (COW), cache,
VDO, raid4/5/6/10 LVs are DETECTED and reported as not reconstructed (the LV is listed with an error, not read).

A VG can span several PVs; PVs are matched by their UUID (label) against the metadata. PVs found in other evidence
images can be supplied together (multi-image array evidence, see :mod:`analyser.image.arrays`). An LV whose
extents lie on a PV that is not present is listed but not opened (its reads would be incomplete).

Format reference: libyal libvslvm documentation "Logical Volume Manager (LVM) format" (J. Metz, CC BY-SA /
LGPL project documentation); LVM2's on-disk text format as written by the lvm2 tools. Implementation is original.
"""
from __future__ import annotations

import re
import struct
import zlib

from .raidmap import MappedSource

LABEL = b"LABELONE"
PV_TYPE = b"LVM2 001"
MDA_MAGIC = b" LVM2 x[5A%r0N*>"
INITIAL_CRC = 0xF597A6CF
SECTOR = 512


def lvm_crc(data: bytes, init: int = INITIAL_CRC) -> int:
    """LVM2's CRC-32 (reflected 0xEDB88320, given initial value, no final inversion)."""
    return zlib.crc32(data, init ^ 0xFFFFFFFF) ^ 0xFFFFFFFF


def _fmt_uuid(u: str) -> str:
    u = u.replace("-", "")
    if len(u) != 32:
        return u
    return "-".join((u[0:6], u[6:10], u[10:14], u[14:18], u[18:22], u[22:26], u[26:32]))


# --------------------------------------------------------------------------- text metadata parser

_TOKEN = re.compile(r'\s*(?:(#[^\n]*)|("(?:[^"\\]|\\.)*")|(-?\d+)|([A-Za-z_][\w.+\-]*)|(\{|\}|\[|\]|=|,))', re.S)


def parse_metadata(text: str) -> dict:
    """Parse LVM2 text metadata into nested dicts / lists / ints / strings."""
    toks = []
    pos = 0
    n = len(text)
    while pos < n:
        m = _TOKEN.match(text, pos)
        if not m:
            if text[pos:].strip() == "" or text[pos] == "\0":
                break
            raise ValueError(f"LVM metadata: unexpected character at {pos}: {text[pos:pos + 20]!r}")
        pos = m.end()
        if m.group(1):
            continue
        if m.group(2) is not None:
            toks.append(("s", bytes(m.group(2)[1:-1], "utf-8").decode("unicode_escape")
                         if "\\" in m.group(2) else m.group(2)[1:-1]))
        elif m.group(3) is not None:
            toks.append(("i", int(m.group(3))))
        elif m.group(4) is not None:
            toks.append(("n", m.group(4)))
        elif m.group(5):
            toks.append(("p", m.group(5)))
    i = 0

    def value():
        nonlocal i
        t, v = toks[i]
        if t == "p" and v == "[":
            i += 1
            arr = []
            while not (toks[i][0] == "p" and toks[i][1] == "]"):
                if toks[i][0] == "p" and toks[i][1] == ",":
                    i += 1
                    continue
                arr.append(toks[i][1])
                i += 1
            i += 1
            return arr
        i += 1
        return v

    def section(end_brace: bool) -> dict:
        nonlocal i
        out: dict = {}
        while i < len(toks):
            t, v = toks[i]
            if t == "p" and v == "}":
                i += 1
                if end_brace:
                    return out
                continue
            if t != "n" and t != "s":
                i += 1
                continue
            i += 1
            if i >= len(toks):
                break
            t2, v2 = toks[i]
            if t2 == "p" and v2 == "=":
                i += 1
                out[v] = value()
            elif t2 == "p" and v2 == "{":
                i += 1
                out[v] = section(True)
        return out
    return section(False)


# --------------------------------------------------------------------------- physical volume

class PhysicalVolume:
    def __init__(self, src, label_sector: int, pv_uuid: str, dev_size: int, data_areas, meta_areas,
                 label_crc_ok: bool):
        self.src = src
        self.label_sector = label_sector
        self.uuid = _fmt_uuid(pv_uuid)
        self.dev_size = dev_size
        self.data_areas = data_areas
        self.meta_areas = meta_areas
        self.label_crc_ok = label_crc_ok
        self.metadata: list[tuple[int, str, dict]] = []    # (seqno, vg name, vg dict) found on this PV
        self.errors: list[str] = []

    def to_dict(self) -> dict:
        return {"uuid": self.uuid, "label_sector": self.label_sector, "dev_size": self.dev_size,
                "label_crc_ok": self.label_crc_ok, "metadata_areas": len(self.meta_areas),
                "vgs": sorted({n for _, n, _ in self.metadata}), "errors": self.errors}


def probe(src) -> PhysicalVolume | None:
    """The LVM2 PV on ``src`` (label in one of the first 4 sectors) or None."""
    try:
        head = src.read_at(0, 4 * SECTOR)
    except Exception:  # noqa: BLE001
        return None
    for s in range(4):
        b = head[s * SECTOR:(s + 1) * SECTOR]
        if len(b) < SECTOR or b[:8] != LABEL or b[24:32] != PV_TYPE:
            continue
        sector_xl, crc, off = struct.unpack_from("<QII", b, 8)
        crc_ok = lvm_crc(b[20:SECTOR]) == crc
        if off < 32 or off > SECTOR - 40:
            continue
        p = off
        pv_uuid = b[p:p + 32].decode("ascii", "replace")
        dev_size = struct.unpack_from("<Q", b, p + 32)[0]
        p += 40
        lists = []
        for _ in range(2):
            areas = []
            while p + 16 <= SECTOR:
                o, sz = struct.unpack_from("<QQ", b, p)
                p += 16
                if o == 0:
                    break
                areas.append((o, sz))
            lists.append(areas)
        pv = PhysicalVolume(src, s, pv_uuid, dev_size, lists[0], lists[1], crc_ok)
        _read_metadata(pv)
        return pv
    return None


def _read_metadata(pv: PhysicalVolume) -> None:
    for mda_off, mda_size in pv.meta_areas:
        try:
            h = pv.src.read_at(mda_off, SECTOR)
        except Exception as e:  # noqa: BLE001
            pv.errors.append(f"metadata area at {mda_off} unreadable: {e}")
            continue
        if len(h) < SECTOR or h[4:20] != MDA_MAGIC:
            pv.errors.append(f"no metadata area header at {mda_off}")
            continue
        start, size = struct.unpack_from("<QQ", h, 24)
        size = size or mda_size
        p = 40
        while p + 24 <= SECTOR:
            roff, rsize, rcrc, flags = struct.unpack_from("<QQII", h, p)
            p += 24
            if roff == 0:
                break
            if flags & 1 or rsize == 0 or rsize > 64 << 20:
                continue
            # circular buffer: the text wraps to just after the 512-byte header
            first = min(rsize, size - roff)
            text = pv.src.read_at(mda_off + roff, first)
            if first < rsize:
                text += pv.src.read_at(mda_off + SECTOR, rsize - first)
            crc_ok = lvm_crc(text) == rcrc
            try:
                cfg = parse_metadata(text.split(b"\0")[0].decode("utf-8", "replace"))
            except (ValueError, IndexError) as e:
                pv.errors.append(f"metadata text at {mda_off + roff} could not be parsed: {e}")
                continue
            for name, vg in cfg.items():
                if isinstance(vg, dict) and "physical_volumes" in vg:
                    vg["_crc_ok"] = crc_ok
                    pv.metadata.append((int(vg.get("seqno", 0)), name, vg))


# --------------------------------------------------------------------------- volume groups

class LogicalVolume:
    def __init__(self, vg: "VolumeGroup", name: str, d: dict):
        self.vg = vg
        self.name = name
        self.d = d
        self.status = d.get("status") or []
        self.visible = "VISIBLE" in self.status
        self.uuid = d.get("id")
        self.segments = [v for k, v in sorted(((k, v) for k, v in d.items() if k.startswith("segment")
                                               and isinstance(v, dict)), key=lambda kv: int(kv[1].get(
                                                   "start_extent", 0)))]
        self.extents = sum(int(s.get("extent_count", 0)) for s in self.segments)
        self.size = self.extents * vg.extent_bytes
        self.types = sorted({str(s.get("type", "?")) for s in self.segments})
        self.error: str | None = None
        self.creation_time = d.get("creation_time")
        self.creation_host = d.get("creation_host")

    def source(self, depth: int = 0):
        """A Source over the LV's content, or None with ``error`` set."""
        ext = []
        eb = self.vg.extent_bytes
        missing = []
        for seg in self.segments:
            typ = seg.get("type")
            count = int(seg.get("extent_count", 0))
            length = count * eb
            if typ == "striped":
                stripes = seg.get("stripes") or []
                n = int(seg.get("stripe_count", len(stripes) // 2 or 1))
                pairs = [(stripes[2 * k], int(stripes[2 * k + 1])) for k in range(len(stripes) // 2)]
                if n <= 1 and pairs:
                    pv, pe = pairs[0]
                    src, base = self.vg.pe_location(pv, pe)
                    if src is None:
                        missing.append(pv)
                    ext.append((length, src, base))
                else:
                    chunk = int(seg.get("stripe_size", 128)) * SECTOR
                    from .raidmap import RaidSource
                    subs, offs = [], []
                    for pv, pe in pairs:
                        src, base = self.vg.pe_location(pv, pe)
                        if src is None:
                            missing.append(pv)
                        subs.append(src)
                        offs.append(base)
                    if any(s is None for s in subs):
                        ext.append((length, None, 0))
                        continue
                    rs = RaidSource("0", subs, chunk, offsets=offs, member_size=(count // n) * eb,
                                    size=length, name=f"LV {self.vg.name}/{self.name} striped")
                    ext.append((length, rs, 0))
            elif typ in ("mirror", "raid1"):
                if typ == "mirror":     # mirrors = ["lv_mimage_0", <le offset>, "lv_mimage_1", <le offset>]
                    m = seg.get("mirrors") or []
                    imgs = [(m[k], int(m[k + 1])) for k in range(0, len(m) - 1, 2)]
                else:                   # raids = ["lv_rmeta_0", "lv_rimage_0", ...]
                    imgs = [(x, 0) for i, x in enumerate(seg.get("raids") or []) if i % 2 == 1]
                got = None
                for nm, le in imgs:
                    sub = self.vg.lvs.get(nm)
                    if sub is not None and depth < 4:
                        s = sub.source(depth + 1)
                        if s is not None:
                            got = (s, le * eb)
                            break
                if got is None:
                    self.error = f"{typ} LV: no complete mirror image found"
                    return None
                ext.append((length, got[0], got[1]))
            elif typ == "zero":
                ext.append((length, _Zero(length), 0))
            else:
                kind = {"thin-pool": "thin pool", "thin": "thin volume", "snapshot": "snapshot (COW)",
                        "cache": "cache", "cache-pool": "cache pool", "vdo": "VDO", "vdo-pool": "VDO pool",
                        "error": "error target"}.get(typ, f"segment type '{typ}'")
                self.error = f"LVM {kind} is not reconstructed (unsupported); the LV is listed but not read"
                return None
        if missing:
            desc = []
            for pv in sorted(set(missing)):
                m = self.vg.pv_meta.get(pv, {})
                desc.append(f"{pv} (PV UUID {m.get('id', '?')}, last seen as {m.get('device', '?')})")
            self.error = ("LV extents lie on physical volume(s) not present in this evidence: " + ", ".join(desc)
                          + " - add the other disk image(s) as one array evidence")
            return None
        return MappedSource(ext, f"LV {self.vg.name}/{self.name}")

    def to_dict(self) -> dict:
        return {"name": self.name, "uuid": self.uuid, "size": self.size, "extents": self.extents,
                "segment_types": self.types, "segments": len(self.segments), "visible": self.visible,
                "status": self.status, "creation_time": self.creation_time, "creation_host": self.creation_host,
                "error": self.error}


class _Zero:
    def __init__(self, size):
        self.size = size

    def read_at(self, off, n):
        return b"\0" * max(0, min(n, self.size - off))


class VolumeGroup:
    def __init__(self, name: str, d: dict, pvs: dict[str, PhysicalVolume]):
        self.name = name
        self.d = d
        self.uuid = d.get("id")
        self.seqno = int(d.get("seqno", 0))
        self.extent_size = int(d.get("extent_size", 8192))
        self.extent_bytes = self.extent_size * SECTOR
        self.pv_meta = {k: v for k, v in (d.get("physical_volumes") or {}).items() if isinstance(v, dict)}
        self.pvs = {}                  # metadata pv name -> PhysicalVolume (present)
        for k, v in self.pv_meta.items():
            p = pvs.get(_fmt_uuid(str(v.get("id", ""))))
            if p is not None:
                self.pvs[k] = p
        self.lvs = {k: LogicalVolume(self, k, v) for k, v in (d.get("logical_volumes") or {}).items()
                    if isinstance(v, dict)}
        self.crc_ok = d.get("_crc_ok")

    def pe_location(self, pv_name: str, pe: int):
        meta = self.pv_meta.get(pv_name)
        p = self.pvs.get(pv_name)
        if meta is None or p is None:
            return None, 0
        return p.src, int(meta.get("pe_start", 0)) * SECTOR + pe * self.extent_bytes

    def missing_pvs(self) -> list[str]:
        return [str(v.get("id")) for k, v in self.pv_meta.items() if k not in self.pvs]

    def visible_lvs(self) -> list[LogicalVolume]:
        return [lv for lv in self.lvs.values() if lv.visible]

    def to_dict(self) -> dict:
        return {"type": "lvm", "vg_name": self.name, "vg_uuid": self.uuid, "seqno": self.seqno,
                "extent_size": self.extent_bytes, "physical_volumes": len(self.pv_meta),
                "present_pvs": sorted(str(self.pv_meta[k].get("id")) for k in self.pvs),
                "missing_pvs": self.missing_pvs(), "logical_volumes": sorted(self.lvs),
                "metadata_crc_ok": self.crc_ok}


def assemble(pvs: list[PhysicalVolume]) -> list[VolumeGroup]:
    """Volume groups described by ``pvs`` (newest metadata seqno per VG UUID / name). Deterministic order."""
    by_uuid = {p.uuid: p for p in pvs}
    best: dict[str, tuple[int, str, dict]] = {}
    for p in pvs:
        for seq, name, vg in p.metadata:
            key = str(vg.get("id") or name)
            if key not in best or seq > best[key][0]:
                best[key] = (seq, name, vg)
    out = [VolumeGroup(name, vg, by_uuid) for _seq, name, vg in best.values()]
    out.sort(key=lambda g: (g.name, str(g.uuid)))
    return out
